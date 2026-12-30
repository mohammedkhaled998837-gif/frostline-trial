"""Transport handlers for snapshot import (format version 11).

Routes are keyed by number, stops by route and sequence, and
temperature checks by route and checked time (consumed
one-for-one, since identical manual readings repeat). Orders are
not snapshot entities: a stop names its order by reference and
links only when that order already exists, and proof of
delivery never mutates order fulfilment. A completed or
cancelled route is terminal: an identical re-import converges,
any rewrite is refused, and new stops or checks cannot land
under a pre-existing finished route. Validation mirrors the
transport service, including its route clock and one-open-route
per order rule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _consumed_existing,
    _date,
    _existing_row,
    _field_upsert,
    _guard_numbered_parent,
    _history_field_upsert,
    _int,
    _opt_int,
    _opt_timestamp,
    _parent_row,
    _required_timestamp,
    _resolve,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.transport_common import MAX_COST_CENTS, MAX_QTY
from frostline.transport_reports import EXCEPTION_KINDS, ROUTE_STATUSES, STOP_STATUSES
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL_ROUTES = ("completed", "cancelled")
_MAX_TEMP_MILLI = 80_000


def _route_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "route_number"), field="route number")
    return _parent_row(imp.conn, "transport_routes", "number", number, "transport route")


def _guard_route_child(
    imp: _Importer,
    route: Any,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    _guard_numbered_parent(
        imp, "transport_routes", "route", route, _TERMINAL_ROUTES, existing_row, fields, values
    )


def _temp(row: dict[str, Any], field: str) -> int | None:
    value = _opt_int(row, field)
    if value is None:
        return None
    return require_int_range(
        value, field=field.replace("_", " "), minimum=-_MAX_TEMP_MILLI, maximum=_MAX_TEMP_MILLI
    )


def _cost(row: dict[str, Any], field: str) -> int:
    return require_int_range(
        _int(row, field), field=field.replace("_", " "), minimum=0, maximum=MAX_COST_CENTS
    )


def import_transport_routes(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "route_date",
        "vehicle_plate",
        "driver_name",
        "status",
        "planned_depart_at",
        "departed_at",
        "completed_at",
        "cancelled_at",
        "cancel_reason",
        "temp_min_milli",
        "temp_max_milli",
        "fuel_cents",
        "tolls_cents",
        "driver_cents",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="route number")
        status = require_choice(
            _text(row, "status", default="planned"), ROUTE_STATUSES, field="status"
        )
        stamps = {
            "departed_at": _opt_timestamp(row, "departed_at"),
            "completed_at": _opt_timestamp(row, "completed_at"),
            "cancelled_at": _opt_timestamp(row, "cancelled_at"),
        }
        _check_stamps(
            f"route {number}",
            status,
            stamps,
            {
                "departed_at": ("in_progress", "completed"),
                "completed_at": ("completed",),
                "cancelled_at": ("cancelled",),
            },
        )
        if stamps["completed_at"] and stamps["completed_at"] < stamps["departed_at"]:
            raise ValidationError(f"route {number} completed before it departed")
        cancel_reason = optional_text(_text(row, "cancel_reason"), field="cancel reason")
        if status != "cancelled" and cancel_reason:
            raise ValidationError(f"route {number} is {status} but carries a cancel reason")
        temp_min = _temp(row, "temp_min_milli")
        temp_max = _temp(row, "temp_max_milli")
        if temp_min is not None and temp_max is not None and temp_min > temp_max:
            raise ValidationError(f"route {number} minimum temperature is above its maximum")
        values = (
            _date(row, "route_date"),
            require_code(_text(row, "vehicle_plate"), field="vehicle plate"),
            require_text(_text(row, "driver_name"), field="driver name", max_length=120),
            status,
            _opt_timestamp(row, "planned_depart_at"),
            stamps["departed_at"],
            stamps["completed_at"],
            stamps["cancelled_at"],
            cancel_reason,
            temp_min,
            temp_max,
            _cost(row, "fuel_cents"),
            _cost(row, "tolls_cents"),
            _cost(row, "driver_cents"),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "transport_routes", "number", number)
        _terminal_field_upsert(
            imp,
            "transport_routes",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"route {number}",
            terminal_statuses=_TERMINAL_ROUTES,
            key_field="number",
        )

    imp._each("transport_routes", rows, handle)


def _check_stop_pod(
    sequence: int,
    *,
    status: str,
    expected: int,
    received: int | None,
    signature: str,
    exception: str,
) -> None:
    """Proof of delivery must tell the same story as the status."""
    if status == "delivered":
        if received is None or received <= 0:
            raise ValidationError(f"stop {sequence} is delivered but received quantity disagrees")
        if received > expected:
            raise ValidationError(f"stop {sequence} received {received} above expected {expected}")
        if not signature:
            raise ValidationError(f"stop {sequence} delivered without a signature")
        if received < expected and not exception:
            raise ValidationError(f"stop {sequence} delivered short without an exception")
    elif status == "failed":
        if received != 0:
            raise ValidationError(f"stop {sequence} failed but carries received quantity")
        if not exception:
            raise ValidationError(f"stop {sequence} failed without an exception")
    elif received is not None or signature or exception:
        raise ValidationError(f"stop {sequence} is {status} but carries proof of delivery")


def import_transport_stops(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "order_id",
        "status",
        "planned_at",
        "arrived_at",
        "departed_at",
        "expected_qty",
        "received_qty",
        "signature_name",
        "exception_kind",
        "exception_note",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        route = _route_parent(imp, row)
        sequence = require_int_range(
            _int(row, "sequence"), field="sequence", minimum=1, maximum=100_000
        )
        reference = require_code(_text(row, "order_reference"), field="order reference")
        order_id = _resolve(
            imp.conn,
            "SELECT id FROM orders WHERE reference = ?",
            (reference,),
            "order",
            reference,
        )
        status = require_choice(
            _text(row, "status", default="pending"), STOP_STATUSES, field="status"
        )
        arrived_at = _opt_timestamp(row, "arrived_at")
        departed_at = _opt_timestamp(row, "departed_at")
        expectations = {
            "pending": (False, False),
            "arrived": (True, False),
            "delivered": (True, True),
            "failed": (True, True),
        }[status]
        if (bool(arrived_at), bool(departed_at)) != expectations:
            raise ValidationError(
                f"stop {sequence} on route {route['number']} is {status} "
                "but its lifecycle stamps disagree"
            )
        route_departed = str(route["departed_at"])
        for label, stamp in (("arrived", arrived_at), ("departed", departed_at)):
            if stamp and route_departed and stamp < route_departed:
                raise ValidationError(
                    f"stop {sequence} {label} at {stamp} before route "
                    f"{route['number']} departed at {route_departed}"
                )
        if arrived_at and departed_at and departed_at < arrived_at:
            raise ValidationError(f"stop {sequence} departed before it arrived")
        expected = require_int_range(
            _int(row, "expected_qty"), field="expected quantity", minimum=0, maximum=MAX_QTY
        )
        received = _opt_int(row, "received_qty")
        if received is not None:
            received = require_int_range(
                received, field="received quantity", minimum=0, maximum=MAX_QTY
            )
        signature = optional_text(
            _text(row, "signature_name"), field="signature name", max_length=120
        )
        exception = _text(row, "exception_kind").strip().lower()
        if exception:
            exception = require_choice(exception, EXCEPTION_KINDS, field="exception kind")
        _check_stop_pod(
            sequence,
            status=status,
            expected=expected,
            received=received,
            signature=signature,
            exception=exception,
        )
        values = (
            order_id,
            status,
            _opt_timestamp(row, "planned_at"),
            arrived_at,
            departed_at,
            expected,
            received,
            signature,
            exception,
            optional_text(_text(row, "exception_note"), field="exception note"),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM transport_stops WHERE route_id = ? AND sequence = ?",
            (int(route["id"]), sequence),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        duplicate = imp.conn.execute(
            "SELECT sequence FROM transport_stops "
            "WHERE route_id = ? AND order_id = ? AND sequence != ?",
            (int(route["id"]), order_id, sequence),
        ).fetchone()
        if duplicate is not None:
            raise ValidationError(
                f"order {reference} already rides route {route['number']} "
                f"at sequence {duplicate['sequence']}"
            )
        if str(route["status"]) in ("planned", "in_progress"):
            other = imp.conn.execute(
                "SELECT r.number FROM transport_stops s "
                "JOIN transport_routes r ON r.id = s.route_id "
                "WHERE s.order_id = ? AND r.id != ? "
                "AND r.status IN ('planned', 'in_progress')",
                (order_id, int(route["id"])),
            ).fetchone()
            if other is not None:
                raise StateError(f"order {reference} already rides open route {other['number']}")
        _guard_route_child(imp, route, existing_row, fields, values)
        _field_upsert(
            imp,
            "transport_stops",
            f"{route['number']}#{sequence}",
            existing,
            table="transport_stops",
            fields=fields,
            values=values,
            insert_prefix=("route_id", "sequence"),
            insert_suffix=("created_at",),
            insert_values=(
                int(route["id"]),
                sequence,
                *values,
                _timestamp(row, "created_at"),
            ),
        )

    imp._each("transport_stops", rows, handle)


def import_transport_temp_checks(imp: _Importer, rows: list[Any]) -> None:
    fields = ("checked_at", "temp_milli", "note", "created_at")
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        route = _route_parent(imp, row)
        checked_at = _required_timestamp(row, "checked_at")
        departed = str(route["departed_at"])
        if departed and checked_at < departed:
            raise ValidationError(
                f"temperature check at {checked_at} predates route "
                f"{route['number']} departing at {departed}"
            )
        temp = _temp(row, "temp_milli")
        if temp is None:
            raise ValidationError("temp_milli must be a whole number")
        values = (
            checked_at,
            temp,
            optional_text(_text(row, "note"), field="note"),
            _timestamp(row, "created_at"),
        )
        candidates = imp.conn.execute(
            "SELECT * FROM transport_temp_checks WHERE route_id = ? "
            "AND checked_at = ? AND temp_milli = ? AND note = ? "
            "AND created_at = ? ORDER BY id",
            (int(route["id"]), *values),
        ).fetchall()
        key = (int(route["id"]), *values)
        existing_row = _consumed_existing(consumed, key, list(candidates))
        _guard_route_child(imp, route, existing_row, fields, values)
        _history_field_upsert(
            imp,
            "transport_temp_checks",
            f"{route['number']}@{checked_at}",
            existing_row,
            table="transport_temp_checks",
            fields=fields,
            values=values,
            insert_prefix=("route_id",),
            insert_values=(int(route["id"]), *values),
            label=f"temperature check on {route['number']}",
        )

    imp._each("transport_temp_checks", rows, handle)


def validate_transport_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-judge route completion for routes this import created.

    A completed route claims every stop was settled and at least
    one stop rode; a departed route claims the same minimum.
    """
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("transport_routes", number):
            continue
        route = _existing_row(imp.conn, "transport_routes", "number", number)
        if route is None or str(route["status"]) not in (
            "in_progress",
            "completed",
        ):
            continue
        counts = imp.conn.execute(
            "SELECT COUNT(*) AS stops, "
            "SUM(status IN ('pending', 'arrived')) AS open_stops "
            "FROM transport_stops WHERE route_id = ?",
            (int(route["id"]),),
        ).fetchone()
        problems = []
        if counts is None or not counts["stops"]:
            problems.append("no stops")
        if str(route["status"]) == "completed" and counts is not None and counts["open_stops"]:
            problems.append("stops still open")
        if problems:
            imp.errors.append(
                {
                    "entity": "transport_routes",
                    "key": number,
                    "error": f"route {number} is {route['status']} but " + ", ".join(problems),
                }
            )
