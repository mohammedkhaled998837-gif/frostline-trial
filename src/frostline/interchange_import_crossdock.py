"""Cross-dock handlers for snapshot import (format version 10).

Lanes are keyed by their location code, flows by number, and flow
allocations by the allocation they created, named operationally
(order, product, lot, location, quantity, status, creation time)
and consumed one-for-one when identical allocations repeat.
Receipts, orders, and allocations are not snapshot entities, so a
flow links only when its receipt, receipt line, target order, and
lot already exist. A retired lane and a dispatched, diverted, or
cancelled flow are terminal: an identical re-import converges,
any rewrite is refused, and new flow allocations cannot land
under a pre-existing finished flow (restoring finished history
into a fresh database still works, because the flow arrives in
the same document).

Validation mirrors the cross-dock service: a lane is a dock
location, one open flow per receipt line, counters never promise
more than was staged, an exception hold names its kind, and the
lifecycle stamps agree with the counters. Flows this import
created are re-judged after their allocation links land: the
links must sum to the allocated counter, and a lane taken out of
service must not still hold staged units.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.crossdock_reports import EXCEPTION_KINDS, FLOW_STATUSES, LANE_STATUSES
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _check_retired,
    _consumed_existing,
    _existing_row,
    _guard_child,
    _history_field_upsert,
    _int,
    _opt_timestamp,
    _optional_code,
    _parent_row,
    _required_timestamp,
    _resolve_lot,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.validation import optional_text, require_choice, require_code, require_int_range

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL_FLOWS = ("dispatched", "diverted", "cancelled")
_OPEN_FLOWS = ("planned", "staged", "exception")
_ALLOCATION_STATUSES = ("reserved", "picked", "released", "shipped")
_MAX_QTY = 100_000_000


def _qty(row: dict[str, Any], field: str, *, minimum: int = 0) -> int:
    return require_int_range(
        _int(row, field), field=field.replace("_", " "), minimum=minimum, maximum=_MAX_QTY
    )


def import_crossdock_lanes(imp: _Importer, rows: list[Any]) -> None:
    fields = ("dwell_sla_minutes", "status", "note", "retired_at")

    def handle(row: dict[str, Any]) -> None:
        location_code = require_code(_text(row, "location_code"), field="location code")
        location = _parent_row(imp.conn, "locations", "code", location_code, "location")
        if str(location["kind"]) != "dock":
            raise ValidationError(
                f"location {location_code} is a {location['kind']} location; "
                "cross-dock lanes must be dock locations"
            )
        status = require_choice(
            _text(row, "status", default="active"), LANE_STATUSES, field="status"
        )
        retired_at = _opt_timestamp(row, "retired_at")
        _check_retired(f"lane {location_code}", status, retired_at)
        values = (
            require_int_range(
                _int(row, "dwell_sla_minutes", default=240),
                field="dwell sla minutes",
                minimum=1,
                maximum=10080,
            ),
            status,
            optional_text(_text(row, "note"), field="note"),
            retired_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM crossdock_lanes WHERE location_id = ?",
            (int(location["id"]),),
        ).fetchone()
        _terminal_field_upsert(
            imp,
            "crossdock_lanes",
            location_code,
            existing_row,
            table="crossdock_lanes",
            fields=fields,
            values=values,
            insert_prefix=("location_id",),
            insert_suffix=("created_at",),
            insert_split=3,
            insert_values=(
                int(location["id"]),
                *values[:3],
                _timestamp(row, "created_at"),
                values[3],
            ),
            label=f"lane {location_code}",
            terminal_statuses=("retired",),
        )

    imp._each("crossdock_lanes", rows, handle)


def _flow_values(imp: _Importer, row: dict[str, Any], number: str) -> tuple[Any, ...]:
    lane_code = require_code(_text(row, "lane_code"), field="lane code")
    lane = imp.conn.execute(
        "SELECT ln.* FROM crossdock_lanes ln "
        "JOIN locations loc ON loc.id = ln.location_id WHERE loc.code = ?",
        (lane_code,),
    ).fetchone()
    if lane is None:
        raise NotFoundError("cross-dock lane", lane_code)
    receipt_reference = require_code(_text(row, "receipt_reference"), field="receipt reference")
    receipt = _parent_row(imp.conn, "receipts", "reference", receipt_reference, "receipt")
    customer_code = require_code(_text(row, "customer_code"), field="customer code")
    customer = _parent_row(imp.conn, "customers", "code", customer_code, "customer")
    if int(receipt["customer_id"]) != int(customer["id"]):
        raise ValidationError(
            f"receipt {receipt_reference} does not belong to customer {customer_code}"
        )
    sku = require_code(_text(row, "sku"), field="sku")
    product = imp.conn.execute(
        "SELECT * FROM products WHERE customer_id = ? AND sku = ?",
        (int(customer["id"]), sku),
    ).fetchone()
    if product is None:
        raise NotFoundError("product", f"{customer_code}/{sku}")
    receipt_lot_code = require_code(_text(row, "receipt_lot_code"), field="receipt lot code")
    line = imp.conn.execute(
        "SELECT * FROM receipt_lines WHERE receipt_id = ? AND product_id = ? AND lot_code = ?",
        (int(receipt["id"]), int(product["id"]), receipt_lot_code),
    ).fetchone()
    if line is None:
        raise NotFoundError(
            "receipt line", f"{receipt_reference}/{customer_code}/{sku}/{receipt_lot_code}"
        )
    order_reference = _optional_code(row, "order_reference")
    order_id: int | None = None
    if order_reference:
        order = _parent_row(imp.conn, "orders", "reference", order_reference, "order")
        if int(order["customer_id"]) != int(customer["id"]):
            raise ValidationError(
                f"order {order_reference} does not belong to customer {customer_code}"
            )
        order_id = int(order["id"])
    lot_code = _optional_code(row, "lot_code")
    lot_id = _resolve_lot(imp.conn, customer_code, sku, lot_code) if lot_code else None
    counters = _flow_counters(row, number, lot_id)
    values = (
        int(receipt["id"]),
        int(line["id"]),
        int(lane["id"]),
        order_id,
        int(product["id"]),
        lot_id,
        *counters,
    )
    return values, lane, line


def _flow_counters(row: dict[str, Any], number: str, lot_id: int | None) -> tuple[Any, ...]:
    """Status, counters, exception, and stamps, judged together."""
    status = require_choice(_text(row, "status", default="planned"), FLOW_STATUSES, field="status")
    expected = _qty(row, "expected_qty", minimum=1)
    staged = _qty(row, "staged_qty")
    damaged = _qty(row, "damaged_qty")
    allocated = _qty(row, "allocated_qty")
    dispatched = _qty(row, "dispatched_qty")
    diverted = _qty(row, "diverted_qty")
    if staged + damaged > expected:
        raise ValidationError(
            f"flow {number} counted {staged + damaged} units against {expected} planned"
        )
    if allocated > staged or dispatched > allocated or diverted > staged - allocated:
        raise ValidationError(f"flow {number} counters promise more than was staged")
    if staged > 0 and lot_id is None:
        raise ValidationError(f"flow {number} staged units but names no lot")
    exception_kind = _text(row, "exception_kind").strip().lower()
    if exception_kind:
        exception_kind = require_choice(exception_kind, EXCEPTION_KINDS, field="exception kind")
    if status == "exception" and not exception_kind:
        raise ValidationError(f"flow {number} is on exception hold but names no kind")
    if status in ("planned", "staged") and exception_kind:
        raise ValidationError(f"flow {number} is {status} but carries an exception kind")
    if status == "planned" and (staged or allocated or dispatched or diverted):
        raise ValidationError(f"flow {number} is planned but already staged units")
    if status == "cancelled" and (staged or allocated or dispatched or diverted):
        raise ValidationError(f"flow {number} is cancelled but staged units")
    if status == "dispatched" and (not dispatched or dispatched + diverted < staged):
        raise ValidationError(f"flow {number} is dispatched but units remain in the lane")
    if status == "diverted" and (dispatched or not staged or diverted < staged):
        raise ValidationError(f"flow {number} is diverted but its counters disagree")
    staged_at, dispatched_at, closed_at = _flow_stamps(
        row, number, status=status, staged=staged, dispatched=dispatched
    )
    return (
        status,
        expected,
        staged,
        damaged,
        allocated,
        dispatched,
        diverted,
        exception_kind,
        optional_text(_text(row, "exception_note"), field="exception note"),
        _required_timestamp(row, "planned_at"),
        staged_at,
        dispatched_at,
        closed_at,
        optional_text(_text(row, "note"), field="note"),
    )


def _flow_stamps(
    row: dict[str, Any], number: str, *, status: str, staged: int, dispatched: int
) -> tuple[str, str, str]:
    staged_at = _opt_timestamp(row, "staged_at")
    dispatched_at = _opt_timestamp(row, "dispatched_at")
    closed_at = _opt_timestamp(row, "closed_at")
    if bool(staged_at) != bool(staged):
        raise ValidationError(f"flow {number} staged_at disagrees with its staged quantity")
    if bool(dispatched_at) != bool(dispatched):
        raise ValidationError(f"flow {number} dispatched_at disagrees with its quantity")
    if (status in _TERMINAL_FLOWS) != bool(closed_at):
        raise ValidationError(f"flow {number} is {status} but its closed_at disagrees")
    if staged_at and dispatched_at and dispatched_at < staged_at:
        raise ValidationError(f"flow {number} dispatched before it staged")
    return staged_at, dispatched_at, closed_at


def import_crossdock_flows(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "receipt_id",
        "receipt_line_id",
        "lane_id",
        "order_id",
        "product_id",
        "lot_id",
        "status",
        "expected_qty",
        "staged_qty",
        "damaged_qty",
        "allocated_qty",
        "dispatched_qty",
        "diverted_qty",
        "exception_kind",
        "exception_note",
        "planned_at",
        "staged_at",
        "dispatched_at",
        "closed_at",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="flow number")
        values, lane, line = _flow_values(imp, row, number)
        status = str(values[6])
        existing_row = _existing_row(imp.conn, "crossdock_flows", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if status in _OPEN_FLOWS:
            clash = imp.conn.execute(
                "SELECT number FROM crossdock_flows WHERE receipt_line_id = ? "
                "AND status IN ('planned', 'staged', 'exception') AND id <> ?",
                (int(line["id"]), existing if existing is not None else -1),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"receipt line already has open cross-dock flow {clash['number']}"
                )
            if (
                str(lane["status"]) == "retired"
                and existing is None
                and not imp.was_created("crossdock_lanes", _text(row, "lane_code").strip().upper())
            ):
                raise StateError(f"lane {_text(row, 'lane_code')} is retired")
        _terminal_field_upsert(
            imp,
            "crossdock_flows",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"flow {number}",
            terminal_statuses=_TERMINAL_FLOWS,
            key_field="number",
        )

    imp._each("crossdock_flows", rows, handle)


def import_crossdock_flow_allocations(imp: _Importer, rows: list[Any]) -> None:
    fields = ("allocation_id", "order_id", "qty_units")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        flow_number = require_code(_text(row, "flow_number"), field="flow number")
        flow = _parent_row(imp.conn, "crossdock_flows", "number", flow_number, "cross-dock flow")
        order_reference = require_code(_text(row, "order_reference"), field="order reference")
        order = _parent_row(imp.conn, "orders", "reference", order_reference, "order")
        sku = require_code(_text(row, "sku"), field="sku")
        lot_code = require_code(_text(row, "lot_code"), field="lot code")
        location_code = require_code(_text(row, "location_code"), field="location code")
        allocation_qty = _qty(row, "allocation_qty_units", minimum=1)
        allocation_status = require_choice(
            _text(row, "allocation_status"), _ALLOCATION_STATUSES, field="allocation status"
        )
        allocation_created = _required_timestamp(row, "allocation_created_at")
        qty = _qty(row, "qty_units", minimum=1)
        created_at = _timestamp(row, "created_at")
        identity = (
            int(order["id"]),
            sku,
            lot_code,
            location_code,
            allocation_qty,
            allocation_status,
            allocation_created,
        )
        candidates = imp.conn.execute(
            "SELECT a.* FROM allocations a "
            "JOIN order_lines ol ON ol.id = a.order_line_id "
            "JOIN products p ON p.id = ol.product_id "
            "JOIN lots lo ON lo.id = a.lot_id "
            "JOIN locations loc ON loc.id = a.location_id "
            "WHERE ol.order_id = ? AND p.sku = ? AND lo.lot_code = ? "
            "AND loc.code = ? AND a.qty_units = ? AND a.status = ? "
            "AND a.created_at = ? ORDER BY a.id",
            identity,
        ).fetchall()
        allocation = _consumed_existing(consumed, identity, candidates)
        if allocation is None:
            raise NotFoundError("allocation", f"{order_reference}/{sku}/{lot_code}@{location_code}")
        values = (int(allocation["id"]), int(order["id"]), qty)
        existing_row = imp.conn.execute(
            "SELECT * FROM crossdock_flow_allocations WHERE flow_id = ? AND allocation_id = ?",
            (int(flow["id"]), int(allocation["id"])),
        ).fetchone()
        _guard_child(
            imp,
            parent_entity="crossdock_flows",
            parent_key=flow_number,
            parent_status=str(flow["status"]),
            terminal_statuses=_TERMINAL_FLOWS,
            label=f"flow {flow_number} is {flow['status']}",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _history_field_upsert(
            imp,
            "crossdock_flow_allocations",
            f"{flow_number}/{order_reference}/{sku}/{lot_code}",
            existing_row,
            table="crossdock_flow_allocations",
            fields=fields,
            values=values,
            insert_prefix=("flow_id",),
            insert_suffix=("created_at",),
            insert_values=(int(flow["id"]), *values, created_at),
            label=f"flow allocation {flow_number}",
        )

    imp._each("crossdock_flow_allocations", rows, handle)


def validate_crossdock_coherence(imp: _Importer, lanes: list[Any], flows: list[Any]) -> None:
    """Re-judge flows and lanes this import created.

    A created flow's allocation links must sum to its allocated
    counter, and a lane this import created out of service must
    not hold staged units from open flows.
    """
    for row in flows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("crossdock_flows", number):
            continue
        flow = _existing_row(imp.conn, "crossdock_flows", "number", number)
        if flow is None:
            continue
        linked = imp.conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) AS qty "
            "FROM crossdock_flow_allocations WHERE flow_id = ?",
            (int(flow["id"]),),
        ).fetchone()
        if linked is not None and int(linked["qty"]) != int(flow["allocated_qty"]):
            imp.errors.append(
                {
                    "entity": "crossdock_flow_allocations",
                    "key": number,
                    "error": f"flow {number} allocation links sum to {linked['qty']} "
                    f"but its allocated counter is {flow['allocated_qty']}",
                }
            )
    for row in lanes:
        if not isinstance(row, dict):
            continue
        code = _text(row, "location_code").strip().upper()
        if not code or not imp.was_created("crossdock_lanes", code):
            continue
        lane = imp.conn.execute(
            "SELECT ln.* FROM crossdock_lanes ln "
            "JOIN locations loc ON loc.id = ln.location_id WHERE loc.code = ?",
            (code,),
        ).fetchone()
        if lane is None or str(lane["status"]) == "active":
            continue
        holding = imp.conn.execute(
            "SELECT COALESCE(SUM(staged_qty - dispatched_qty - diverted_qty), 0) "
            "AS units FROM crossdock_flows WHERE lane_id = ? "
            "AND status IN ('planned', 'staged', 'exception')",
            (int(lane["id"]),),
        ).fetchone()
        if holding is not None and int(holding["units"]) > 0:
            imp.errors.append(
                {
                    "entity": "crossdock_lanes",
                    "key": code,
                    "error": f"lane {code} is {lane['status']} but still holds "
                    f"{holding['units']} staged units",
                }
            )
