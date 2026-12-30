"""Cross-dock operations: lanes, flows, staging, and exceptions.

A cross-dock flow flags one inbound receipt line to bypass storage.
Units are staged into a registered lane (a ``dock``-kind location)
as an ordinary lot, allocated explicitly to outbound orders --
FEFO confirmation never touches dock locations, so staging stock is
only promised through here -- and dispatched by picking those
allocations through the ordinary order path (allocation, dispatch,
and diversion live in :mod:`frostline.crossdock_dispatch` and are
re-exported here). Units that will not ship in time can be diverted
into storage instead.

- One open flow per receipt line; a second flag is a conflict.
- Staging counts against the receipt line exactly like putaway
  receiving (over-receipt only when explicitly allowed), and
  damaged units land in the quarantine sibling lot with a damage
  event, never in the lane. Damage puts the flow on exception
  hold: allocation may continue, dispatch waits for resolution.
- Allocating to a draft order confirms it (partially, like
  ``confirm_partial``) under the same credit guard, because a draft
  holding reservations that a later FEFO confirm would double-count
  is worse than an honest partial confirmation.
- Every state check runs inside the write transaction, and stock
  reservation uses the same guarded update as FEFO allocation.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.crossdock_dispatch import (
    allocate_flow,
    cancel_flow,
    dispatch_flow,
    divert_flow,
    report_exception,
    resolve_exception,
)
from frostline.crossdock_reports import (
    DEFAULT_DWELL_SLA_MINUTES,
    OPEN_FLOW_STATUSES,
    flow_row,
    get_flow,
    get_lane,
    lane_row,
    list_flows,
    list_lanes,
)
from frostline.crossdock_schema import require_crossdock_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.inventory_common import (
    apply_stock_delta,
    ensure_capacity,
    ensure_location_writable,
    location_row,
    record_movement,
)
from frostline.numbering import next_document_number
from frostline.orders_common import _order_row
from frostline.receiving_core import line_row, receipt_row, validate_expiry
from frostline.receiving_putaway import _apply_damaged_units, _get_or_create_lot
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import (
    optional_text,
    require_choice,
    require_int_range,
    require_non_negative_int,
    require_positive_int,
)

__all__ = [
    "allocate_flow",
    "cancel_flow",
    "create_lane",
    "dispatch_flow",
    "divert_flow",
    "get_flow",
    "get_lane",
    "list_flows",
    "list_lanes",
    "plan_flow",
    "report_exception",
    "resolve_exception",
    "set_lane_status",
    "stage_flow",
]


def create_lane(
    conn: sqlite3.Connection,
    *,
    location_code: str,
    dwell_sla_minutes: int = DEFAULT_DWELL_SLA_MINUTES,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a dock-kind location as a cross-dock staging lane."""
    require_crossdock_schema(conn)
    sla = require_int_range(dwell_sla_minutes, field="dwell_sla_minutes", minimum=1, maximum=10080)
    with db.transaction(conn):
        location = location_row(conn, location_code)
        if location["kind"] != "dock":
            raise ValidationError(
                f"location {location['code']} is a {location['kind']} location; "
                "cross-dock lanes must be dock locations"
            )
        existing = conn.execute(
            "SELECT id FROM crossdock_lanes WHERE location_id = ?", (int(location["id"]),)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"location {location['code']} is already a cross-dock lane")
        conn.execute(
            "INSERT INTO crossdock_lanes (location_id, dwell_sla_minutes, note, "
            "created_at) VALUES (?, ?, ?, ?)",
            (int(location["id"]), sla, optional_text(note, field="note"), now_ts()),
        )
        audit.record(
            conn,
            actor,
            "crossdock.lane.create",
            "crossdock_lane",
            str(location["code"]),
            {"dwell_sla_minutes": sla},
        )
    return get_lane(conn, str(location["code"]))


def set_lane_status(
    conn: sqlite3.Connection,
    *,
    location_code: str,
    status: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move a lane between active/maintenance, or retire it.

    Taking a lane out of service is refused while it still holds
    staged units: the goods have to dispatch or divert first, so a
    lane never goes dark with freight sitting in it. Retired is
    terminal.
    """
    require_crossdock_schema(conn)
    target = require_choice(status, ("active", "maintenance", "retired"), field="status")
    with db.transaction(conn):
        lane = lane_row(conn, location_code)
        if lane["status"] == "retired" and target != "retired":
            raise StateError(f"lane {lane['location_code']} is retired and cannot reopen")
        if target == "retired":
            open_flows = conn.execute(
                "SELECT COUNT(*) AS n FROM crossdock_flows WHERE lane_id = ? "
                "AND status IN ('planned', 'staged', 'exception')",
                (int(lane["id"]),),
            ).fetchone()
            if int(open_flows["n"]) > 0:
                raise StateError(
                    f"lane {lane['location_code']} still has {open_flows['n']} open "
                    "flow(s); close or cancel them before retiring the lane"
                )
        if target != "active":
            holding = conn.execute(
                "SELECT COALESCE(SUM(staged_qty - dispatched_qty - diverted_qty), 0) "
                "AS units FROM crossdock_flows WHERE lane_id = ? "
                "AND status IN ('planned', 'staged', 'exception')",
                (int(lane["id"]),),
            ).fetchone()
            if int(holding["units"]) > 0:
                raise StateError(
                    f"lane {lane['location_code']} still holds {holding['units']} staged "
                    "units; dispatch or divert them before taking it out of service"
                )
        conn.execute(
            "UPDATE crossdock_lanes SET status = ?, retired_at = ? WHERE id = ?",
            (target, now_ts() if target == "retired" else "", int(lane["id"])),
        )
        audit.record(
            conn,
            actor,
            "crossdock.lane.status",
            "crossdock_lane",
            str(lane["location_code"]),
            {"from": str(lane["status"]), "to": target},
        )
    return get_lane(conn, location_code)


def _open_flow_for_line(conn: sqlite3.Connection, receipt_line_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT number FROM crossdock_flows WHERE receipt_line_id = ? "
        "AND status IN ('planned', 'staged', 'exception')",
        (receipt_line_id,),
    ).fetchone()
    return row


def plan_flow(
    conn: sqlite3.Connection,
    *,
    receipt_reference: str,
    line_id: int,
    lane_code: str,
    order_reference: str | None = None,
    expected_qty: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Flag one receipt line for cross-dock through a lane.

    The receipt may still be expected, arrived, or receiving; a
    completed or cancelled receipt has nothing left to bypass. The
    optional target order must belong to the receipt's customer.
    """
    require_crossdock_schema(conn)
    if isinstance(line_id, bool) or not isinstance(line_id, int) or line_id <= 0:
        raise ValidationError("line_id must be a positive integer")
    with db.transaction(conn):
        receipt = receipt_row(conn, receipt_reference)
        if receipt["status"] not in ("expected", "arrived", "receiving"):
            raise StateError(
                f"receipt {receipt['reference']} is {receipt['status']}; "
                "only an open receipt can be flagged cross-dock"
            )
        line = line_row(conn, int(receipt["id"]), line_id)
        lane = lane_row(conn, lane_code)
        if lane["status"] != "active":
            raise StateError(f"lane {lane['location_code']} is {lane['status']}")
        clash = _open_flow_for_line(conn, line_id)
        if clash is not None:
            raise ConflictError(
                f"receipt line {line_id} already has open cross-dock flow "
                f"{clash['number']}; close it before planning another"
            )
        expected = (
            int(line["expected_qty"])
            if expected_qty is None
            else require_positive_int(expected_qty, field="expected_qty")
        )
        if expected > int(line["expected_qty"]):
            raise ValidationError(
                f"expected_qty {expected} exceeds the receipt line's "
                f"{line['expected_qty']} expected units"
            )
        order_id: int | None = None
        if order_reference:
            order = _order_row(conn, order_reference)
            if int(order["customer_id"]) != int(receipt["customer_id"]):
                raise ValidationError(
                    f"order {order['reference']} belongs to {order['customer_code']}, "
                    f"not receipt customer {receipt['customer_code']}"
                )
            if order["status"] not in ("draft", "confirmed", "picking"):
                raise StateError(
                    f"order {order['reference']} is {order['status']} and cannot "
                    "take cross-dock units"
                )
            order_id = int(order["id"])
        number = next_document_number(conn, prefix="XD", table="crossdock_flows")
        conn.execute(
            "INSERT INTO crossdock_flows (number, receipt_id, receipt_line_id, "
            "lane_id, order_id, product_id, expected_qty, planned_at, note, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(receipt["id"]),
                line_id,
                int(lane["id"]),
                order_id,
                int(line["product_id"]),
                expected,
                now_ts(),
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        audit.record(
            conn,
            actor,
            "crossdock.plan",
            "crossdock_flow",
            number,
            {
                "receipt": str(receipt["reference"]),
                "line_id": line_id,
                "lane": str(lane["location_code"]),
                "order": order_reference or "",
                "expected_qty": expected,
            },
        )
    return get_flow(conn, number)


def _clean_stage_inputs(
    *,
    qty: int,
    damaged_qty: int,
    quarantine_location_code: str | None,
    damage_reason: str,
    allow_over: bool,
    allow_expired: bool,
    at: str | None,
) -> tuple[int, int, str, str]:
    for flag_name, flag in (("allow_over", allow_over), ("allow_expired", allow_expired)):
        if not isinstance(flag, bool):
            raise ValidationError(f"{flag_name} must be true or false, got {flag!r}")
    good = require_non_negative_int(qty, field="qty")
    damaged = require_non_negative_int(damaged_qty, field="damaged_qty")
    if good == 0 and damaged == 0:
        raise ValidationError("nothing to stage: pass qty and/or damaged_qty above zero")
    if damaged == 0 and quarantine_location_code:
        raise ValidationError(
            "quarantine_location_code given but damaged_qty is zero; check the quantities"
        )
    if at is not None and not isinstance(at, str):
        raise ValidationError("at must be an ISO timestamp")
    staged_at = require_not_future(at, field="at") if at is not None else now_ts()
    return good, damaged, optional_text(damage_reason, field="damage reason"), staged_at


def stage_flow(
    conn: sqlite3.Connection,
    *,
    number: str,
    qty: int = 0,
    damaged_qty: int = 0,
    quarantine_location_code: str | None = None,
    damage_reason: str = "",
    allow_over: bool = False,
    allow_expired: bool = False,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Unload units of a planned flow into its staging lane.

    Good units land as the line's lot at the lane location with a
    ``receive`` movement, exactly like putaway but into the lane;
    damaged units follow the ordinary quarantine path and put the
    flow on exception hold. The receipt must be receiving.
    """
    require_crossdock_schema(conn)
    good, damaged, damage_reason, staged_at = _clean_stage_inputs(
        qty=qty,
        damaged_qty=damaged_qty,
        quarantine_location_code=quarantine_location_code,
        damage_reason=damage_reason,
        allow_over=allow_over,
        allow_expired=allow_expired,
        at=at,
    )
    with db.transaction(conn):
        flow = flow_row(conn, number)
        if flow["status"] not in OPEN_FLOW_STATUSES:
            raise StateError(f"flow {flow['number']} is {flow['status']} and cannot stage")
        receipt = receipt_row(conn, str(flow["receipt_reference"]))
        if receipt["status"] != "receiving":
            raise StateError(
                f"receipt {receipt['reference']} is {receipt['status']}; "
                "start receiving before staging cross-dock units"
            )
        lane = lane_row(conn, str(flow["lane_code"]))
        if lane["status"] != "active":
            raise StateError(f"lane {lane['location_code']} is {lane['status']}")
        line = line_row(conn, int(receipt["id"]), int(flow["receipt_line_id"]))
        validate_expiry(str(line["expiry_date"]), allow_expired=allow_expired)
        flow_counted = int(flow["staged_qty"]) + int(flow["damaged_qty"])
        if flow_counted + good + damaged > int(flow["expected_qty"]):
            raise ConflictError(
                f"flow {flow['number']} planned {flow['expected_qty']} units and "
                f"{flow_counted} are already counted; stage the rest through "
                "ordinary putaway or plan a larger flow"
            )
        counted = int(line["received_qty"]) + int(line["damaged_qty"])
        if counted + good + damaged > int(line["expected_qty"]) and not allow_over:
            raise ConflictError(
                f"receipt line {line['id']} expects {line['expected_qty']} units and "
                f"{counted} are already counted; staging {good + damaged} more would "
                "over-receive -- pass allow_over if the extra goods are really accepted"
            )
        lot_id = int(flow["lot_id"]) if flow["lot_id"] else None
        if good > 0:
            location = location_row(conn, str(flow["lane_code"]))
            ensure_location_writable(location)
            ensure_capacity(conn, location, good)
            lot = _get_or_create_lot(
                conn,
                product_id=int(line["product_id"]),
                lot_code=str(line["lot_code"]),
                expiry_date=str(line["expiry_date"]),
                damaged=False,
            )
            lot_id = int(lot["id"])
            apply_stock_delta(conn, lot_id, int(location["id"]), good)
            record_movement(
                conn,
                kind="receive",
                lot_id=lot_id,
                qty_units=good,
                from_location_id=None,
                to_location_id=int(location["id"]),
                reference=str(receipt["reference"]),
                actor=actor,
                note=f"Cross-dock flow {flow['number']} staged in {location['code']}",
            )
            conn.execute(
                "UPDATE receipt_lines SET received_qty = received_qty + ?, "
                "location_id = ? WHERE id = ?",
                (good, int(location["id"]), int(line["id"])),
            )
        if damaged > 0:
            _apply_damaged_units(
                conn,
                receipt=receipt,
                line=line,
                qty=damaged,
                damaged_location_code=quarantine_location_code,
                damage_reason=damage_reason,
                actor=actor,
            )
        status = str(flow["status"])
        exception_kind = str(flow["exception_kind"])
        exception_note = str(flow["exception_note"])
        if damaged > 0 and exception_kind != "damaged":
            # Damage escalates any existing hold (e.g. short): the
            # dispatch-blocking kind must win.
            status = "exception"
            exception_kind = "damaged"
            exception_note = damage_reason.strip() or "damaged units found at staging"
        elif status == "planned" and good > 0:
            status = "staged"
        conn.execute(
            "UPDATE crossdock_flows SET status = ?, lot_id = ?, "
            "staged_qty = staged_qty + ?, damaged_qty = damaged_qty + ?, "
            "staged_at = CASE WHEN staged_at = '' AND ? > 0 THEN ? ELSE staged_at END, "
            "exception_kind = ?, exception_note = ? WHERE id = ?",
            (
                status,
                lot_id,
                good,
                damaged,
                good,
                staged_at,
                exception_kind,
                exception_note,
                int(flow["id"]),
            ),
        )
        audit.record(
            conn,
            actor,
            "crossdock.stage",
            "crossdock_flow",
            str(flow["number"]),
            {"qty": good, "damaged_qty": damaged, "lane": str(flow["lane_code"])},
        )
    return get_flow(conn, number)
