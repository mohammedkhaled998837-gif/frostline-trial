"""Stop lifecycle for delivery routes: planning, arrival, POD.

Stops are added while the route is planned, reached while it is in
progress, and closed by proof of delivery or failure. Proof of
delivery records what the customer signed for and never mutates
order fulfilment. Route creation and completion live in
:mod:`frostline.transport`, which re-exports these functions.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.transport_common import (
    PLANNABLE_ORDER_STATUSES,
    Record,
    _audit,
    _last_event_at,
    _moment,
    _planned_moment,
    _stop_or_raise,
)
from frostline.transport_reports import route_dict, route_row
from frostline.transport_schema import require_transport_schema
from frostline.validation import optional_text, require_code, require_int_range


def add_stop(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    order_reference: str,
    sequence: int | None = None,
    planned_at: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Add an order as a stop on a planned route.

    The expected quantity is snapshotted from the order lines, so a
    later order edit never rewrites what the driver was sent with.
    An order may sit on only one open route at a time.
    """
    require_transport_schema(conn)
    reference = require_code(order_reference, field="order reference")
    planned = _planned_moment(planned_at, field="planned arrival")
    cleaned_note = optional_text(note, field="note")
    seq = (
        require_int_range(sequence, field="sequence", minimum=1, maximum=100_000)
        if sequence is not None
        else None
    )
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "planned":
            raise StateError(
                f"route {route['number']} is {route['status']}; stops can only change while planned"
            )
        order = conn.execute("SELECT * FROM orders WHERE reference = ?", (reference,)).fetchone()
        if order is None:
            raise NotFoundError("order", reference)
        if str(order["status"]) not in PLANNABLE_ORDER_STATUSES:
            raise StateError(
                f"order {reference} is {order['status']}; only "
                f"{', '.join(PLANNABLE_ORDER_STATUSES)} orders can be routed"
            )
        clash = conn.execute(
            "SELECT r.number AS number FROM transport_stops s "
            "JOIN transport_routes r ON r.id = s.route_id "
            "WHERE s.order_id = ? AND r.status IN ('planned', 'in_progress')",
            (int(order["id"]),),
        ).fetchone()
        if clash is not None:
            raise ConflictError(f"order {reference} is already on open route {clash['number']}")
        expected = conn.execute(
            "SELECT COALESCE(SUM(qty_ordered), 0) AS qty FROM order_lines WHERE order_id = ?",
            (int(order["id"]),),
        ).fetchone()
        expected_qty = int(expected["qty"]) if expected is not None else 0
        if expected_qty <= 0:
            raise StateError(f"order {reference} has no units to deliver")
        if seq is None:
            top = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) AS top FROM transport_stops WHERE route_id = ?",
                (int(route["id"]),),
            ).fetchone()
            seq = int(top["top"]) + 1 if top is not None else 1
        taken = conn.execute(
            "SELECT 1 FROM transport_stops WHERE route_id = ? AND sequence = ?",
            (int(route["id"]), seq),
        ).fetchone()
        if taken is not None:
            raise ConflictError(f"route {route['number']} already has a stop at sequence {seq}")
        conn.execute(
            "INSERT INTO transport_stops (route_id, sequence, order_id, "
            "planned_at, expected_qty, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(route["id"]),
                seq,
                int(order["id"]),
                planned,
                expected_qty,
                cleaned_note,
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "stop.add",
            str(route["number"]),
            {"sequence": seq, "order_reference": reference, "expected_qty": expected_qty},
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


def remove_stop(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    sequence: int,
    actor: str | None = None,
) -> Record:
    """Remove a stop from a planned route; sequences are not renumbered."""
    require_transport_schema(conn)
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "planned":
            raise StateError(
                f"route {route['number']} is {route['status']}; stops can only change while planned"
            )
        stop = _stop_or_raise(conn, route, sequence)
        conn.execute("DELETE FROM transport_stops WHERE id = ?", (int(stop["id"]),))
        _audit(
            conn,
            actor,
            "stop.remove",
            str(route["number"]),
            {"sequence": int(stop["sequence"]), "order_reference": str(stop["order_reference"])},
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


def arrive_stop(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    sequence: int,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record arrival at a pending stop on an in-progress route."""
    require_transport_schema(conn)
    moment = _moment(at, field="arrival time")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "in_progress":
            raise StateError(
                f"route {route['number']} is {route['status']}; stops can only "
                "be reached while in progress"
            )
        stop = _stop_or_raise(conn, route, sequence)
        if str(stop["status"]) != "pending":
            raise StateError(f"stop {sequence} on route {route['number']} is {stop['status']}")
        if moment < _last_event_at(conn, route):
            raise ValidationError("arrival time precedes the previous event on the route")
        conn.execute(
            "UPDATE transport_stops SET status = 'arrived', arrived_at = ? WHERE id = ?",
            (moment, int(stop["id"])),
        )
        _audit(
            conn,
            actor,
            "stop.arrive",
            str(route["number"]),
            {"sequence": sequence, "arrived_at": moment},
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


# Proof of delivery lives in ``transport_pod`` (split for size);
# re-exported here so callers see one stop-lifecycle module.
from frostline.transport_pod import _close_stop as _close_stop  # noqa: E402, PLC0414
from frostline.transport_pod import fail_stop as fail_stop  # noqa: E402, PLC0414
from frostline.transport_pod import record_pod as record_pod  # noqa: E402, PLC0414
