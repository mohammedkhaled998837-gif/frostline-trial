"""Dock appointment booking (split from dock)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.blackout import refuse_if_blacked_out
from frostline.dock_reports import (
    APPOINTMENT_KINDS,
    HOLDING_STATUSES,
    REFERENCE_KINDS,
    appointment_dict,
    appointment_row,
    carrier_row,
    door_row,
)
from frostline.dock_schema import require_dock_schema
from frostline.doorhold import refuse_if_door_held
from frostline.doormaint import refuse_if_under_maintenance
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.timeutil import format_ts, now_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
)

Record = dict[str, Any]

# $1,000 per minute of detention is already punitive; beyond that a
# rate is a typo that would manufacture absurd charges.
MAX_DETENTION_RATE_CENTS_PER_MINUTE = 100_000

# Which appointment kinds each door kind accepts.
_DOOR_ACCEPTS: dict[str, tuple[str, ...]] = {
    "inbound": ("receive",),
    "outbound": ("ship",),
    "both": ("receive", "ship"),
}

_audit_appointment = audit.entity_recorder("dock_appointment", "dock.appointment")


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``APT-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="APT", table="dock_appointments")


def _check_bookable(door: sqlite3.Row, carrier: sqlite3.Row, kind: str) -> None:
    if door["status"] != "active":
        raise StateError(
            f"dock door {door['code']} is {door['status']}; bookings need an active door"
        )
    if door["site_status"] == "closed":
        raise StateError(
            f"dock door {door['code']} is at closed site {door['site_code']}; "
            "it takes no new bookings"
        )
    if kind not in _DOOR_ACCEPTS[str(door["kind"])]:
        raise ValidationError(
            f"dock door {door['code']} is {door['kind']}; it cannot take a {kind} appointment"
        )
    if carrier["status"] != "active":
        raise StateError(
            f"carrier {carrier['code']} is {carrier['status']}; bookings need an active carrier"
        )


def book_appointment(
    conn: sqlite3.Connection,
    *,
    door_code: str,
    carrier_code: str,
    kind: str,
    window_start: str,
    window_end: str,
    reference_kind: str = "",
    reference_code: str = "",
    detention_rate_cents_per_minute: int = 0,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Book a door window for a carrier, refusing overlaps and held doors.

    Windows are half-open in effect: an appointment ending at 10:00
    and another starting at 10:00 share the door cleanly, while any
    true overlap with a holding appointment is a conflict naming
    the appointment already there.
    """
    require_dock_schema(conn)
    cleaned_kind = require_choice(kind, APPOINTMENT_KINDS, field="appointment kind")
    start = parse_ts(window_start, field="window start")
    end = parse_ts(window_end, field="window end")
    if end <= start:
        raise ValidationError(
            f"window end {format_ts(end)} must be after window start {format_ts(start)}"
        )
    if end - start > timedelta(days=7):
        raise ValidationError("a dock appointment window cannot exceed 7 days")
    if not isinstance(reference_kind, str) or not isinstance(reference_code, str):
        raise ValidationError("reference kind and reference code must be text")
    cleaned_reference_kind = reference_kind.strip().lower()
    cleaned_reference_code = reference_code.strip()
    if cleaned_reference_kind:
        require_choice(cleaned_reference_kind, REFERENCE_KINDS, field="reference kind")
        if not cleaned_reference_code:
            raise ValidationError("reference code is required with a reference kind")
        cleaned_reference_code = require_code(cleaned_reference_code, field="reference code")
    elif cleaned_reference_code:
        raise ValidationError("reference kind is required with a reference code")
    rate = require_int_range(
        detention_rate_cents_per_minute,
        field="detention rate cents per minute",
        minimum=0,
        maximum=MAX_DETENTION_RATE_CENTS_PER_MINUTE,
    )
    with db_module.transaction(conn):
        door = door_row(conn, door_code)
        carrier = carrier_row(conn, carrier_code)
        _check_bookable(door, carrier, cleaned_kind)
        refuse_if_door_held(conn, str(door["code"]))
        refuse_if_blacked_out(conn, str(door["code"]), format_ts(start), format_ts(end))
        refuse_if_under_maintenance(conn, str(door["code"]), format_ts(start), format_ts(end))
        placeholders = ", ".join("?" for _ in HOLDING_STATUSES)
        clash = conn.execute(
            "SELECT number, window_start, window_end FROM dock_appointments "  # noqa: S608
            f"WHERE door_id = ? AND status IN ({placeholders}) "
            "AND window_start < ? AND window_end > ? ORDER BY window_start",
            (int(door["id"]), *HOLDING_STATUSES, format_ts(end), format_ts(start)),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"dock door {door['code']} is already booked by {clash['number']} "
                f"from {clash['window_start']} to {clash['window_end']}"
            )
        number = _next_number(conn)
        conn.execute(
            "INSERT INTO dock_appointments (number, door_id, carrier_id, kind, "
            "window_start, window_end, reference_kind, reference_code, "
            "detention_rate_cents_per_minute, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(door["id"]),
                int(carrier["id"]),
                cleaned_kind,
                format_ts(start),
                format_ts(end),
                cleaned_reference_kind,
                cleaned_reference_code,
                rate,
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        _audit_appointment(
            conn,
            actor,
            "book",
            number,
            {
                "door_code": door["code"],
                "carrier_code": carrier["code"],
                "kind": cleaned_kind,
                "window_start": format_ts(start),
                "window_end": format_ts(end),
            },
        )
        return appointment_dict(appointment_row(conn, number))
