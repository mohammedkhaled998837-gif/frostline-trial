"""Proof of delivery for delivery-route stops (split from transport_stops)."""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.transport_common import (
    MAX_QTY,
    Record,
    _audit,
    _last_event_at,
    _moment,
    _stop_or_raise,
)
from frostline.transport_reports import EXCEPTION_KINDS, route_dict, route_row
from frostline.transport_schema import require_transport_schema
from frostline.validation import optional_text, require_int_range


def _close_stop(
    conn: sqlite3.Connection,
    route: sqlite3.Row,
    stop: sqlite3.Row,
    *,
    status: str,
    received_qty: int,
    signature_name: str,
    exception_kind: str,
    exception_note: str,
    moment: str,
) -> None:
    arrived = str(stop["arrived_at"]) or moment
    conn.execute(
        "UPDATE transport_stops SET status = ?, arrived_at = ?, departed_at = ?, "
        "received_qty = ?, signature_name = ?, exception_kind = ?, "
        "exception_note = ? WHERE id = ?",
        (
            status,
            arrived,
            moment,
            received_qty,
            signature_name,
            exception_kind,
            exception_note,
            int(stop["id"]),
        ),
    )


def record_pod(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    sequence: int,
    received_qty: int,
    signature_name: str | None = None,
    exception_kind: str | None = None,
    exception_note: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record proof of delivery at a stop.

    A full delivery needs a signature; a short one needs a named
    exception. Nothing received is a failed stop, not a delivery.
    The order itself is not touched.
    """
    require_transport_schema(conn)
    received = require_int_range(
        received_qty, field="received quantity", minimum=0, maximum=MAX_QTY
    )
    signature = optional_text(signature_name, field="signature name", max_length=120)
    if exception_kind is not None and not isinstance(exception_kind, str):
        raise ValidationError(
            f"exception kind must be one of: {', '.join(EXCEPTION_KINDS)}; got {exception_kind!r}"
        )
    kind = (exception_kind or "").strip().lower()
    if kind and kind not in EXCEPTION_KINDS:
        raise ValidationError(
            f"exception kind must be one of: {', '.join(EXCEPTION_KINDS)}; got {exception_kind!r}"
        )
    note = optional_text(exception_note, field="exception note")
    moment = _moment(at, field="delivery time")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "in_progress":
            raise StateError(
                f"route {route['number']} is {route['status']}; proof of "
                "delivery needs an in-progress route"
            )
        stop = _stop_or_raise(conn, route, sequence)
        if str(stop["status"]) not in ("pending", "arrived"):
            raise StateError(f"stop {sequence} on route {route['number']} is {stop['status']}")
        expected = int(stop["expected_qty"])
        if received > expected:
            raise ValidationError(
                f"received quantity {received} exceeds the {expected} units "
                f"sent for order {stop['order_reference']}"
            )
        if received > 0 and not signature:
            raise ValidationError("a signature name is required for a delivery")
        if received < expected and not kind:
            raise ValidationError(
                f"a short delivery needs an exception kind ({', '.join(EXCEPTION_KINDS)})"
            )
        if moment < _last_event_at(conn, route):
            raise ValidationError("delivery time precedes the previous event on the route")
        status = "delivered" if received > 0 else "failed"
        _close_stop(
            conn,
            route,
            stop,
            status=status,
            received_qty=received,
            signature_name=signature,
            exception_kind=kind,
            exception_note=note,
            moment=moment,
        )
        _audit(
            conn,
            actor,
            "stop.pod",
            str(route["number"]),
            {
                "sequence": sequence,
                "received_qty": received,
                "expected_qty": expected,
                "exception_kind": kind,
            },
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


def fail_stop(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    sequence: int,
    exception_kind: str,
    exception_note: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Fail a stop outright (refused at the door, premises closed)."""
    return record_pod(
        conn,
        route_number=route_number,
        sequence=sequence,
        received_qty=0,
        exception_kind=exception_kind,
        exception_note=exception_note,
        at=at,
        actor=actor,
    )
