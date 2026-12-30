"""Dock appointment lifecycle transitions (split from dock)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import db as db_module
from frostline.dock import Record, _audit
from frostline.dock_reports import (
    NO_SHOW_GRACE_MINUTES,
    appointment_dict,
    appointment_row,
    door_row,
)
from frostline.dock_schema import require_dock_schema
from frostline.doorhold import refuse_if_door_held
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.timeutil import (
    format_ts,
    minutes_between,
    now_ts,
    parse_ts,
    require_not_future,
)
from frostline.validation import optional_text


def _transition(
    conn: sqlite3.Connection,
    number: str,
    *,
    allowed: tuple[str, ...],
    verb: str,
) -> sqlite3.Row:
    row = appointment_row(conn, number)
    if row["status"] not in allowed:
        raise StateError(
            f"appointment {row['number']} is {row['status']}; it cannot {verb} "
            f"(needs {' or '.join(allowed)})"
        )
    return row


def _stamp(value: str | None, *, field: str) -> str:
    """An explicit event timestamp, or now; never implausibly future."""
    if value is None:
        return now_ts()
    return require_not_future(value, field=field)


def check_in(
    conn: sqlite3.Connection,
    number: str,
    *,
    arrived_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record the truck's actual arrival against its booked window."""
    require_dock_schema(conn)
    stamp = _stamp(arrived_at, field="arrival time")
    with db_module.transaction(conn):
        row = _transition(conn, number, allowed=("booked",), verb="check in")
        door = door_row(conn, str(row["door_code"]))
        if door["status"] != "active":
            raise StateError(
                f"dock door {door['code']} is {door['status']}; "
                f"appointment {row['number']} cannot check in"
            )
        if door["site_status"] == "closed":
            raise StateError(
                f"dock door {door['code']} is at closed site {door['site_code']}; "
                f"appointment {row['number']} cannot check in"
            )
        refuse_if_door_held(conn, str(door["code"]))
        occupant = conn.execute(
            "SELECT number FROM dock_appointments WHERE door_id = ? AND id <> ? "
            "AND status IN ('checked_in', 'loading') AND arrived_at <= ? "
            "ORDER BY arrived_at LIMIT 1",
            (int(row["door_id"]), int(row["id"]), stamp),
        ).fetchone()
        if occupant is not None:
            raise ConflictError(
                f"appointment {occupant['number']} is still on dock door "
                f"{door['code']}; it must depart before "
                f"{row['number']} can check in"
            )
        conn.execute(
            "UPDATE dock_appointments SET status = 'checked_in', arrived_at = ? WHERE id = ?",
            (stamp, int(row["id"])),
        )
        variance = minutes_between(parse_ts(row["window_start"]), parse_ts(stamp))
        _audit(
            conn,
            actor,
            "dock.appointment.check_in",
            str(row["number"]),
            {"arrived_at": stamp, "variance_minutes": variance},
        )
        return appointment_dict(appointment_row(conn, str(row["number"])))


def start_loading(
    conn: sqlite3.Connection,
    number: str,
    *,
    started_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Mark work started on a checked-in truck."""
    require_dock_schema(conn)
    stamp = _stamp(started_at, field="loading start time")
    with db_module.transaction(conn):
        row = _transition(conn, number, allowed=("checked_in",), verb="start loading")
        if parse_ts(stamp) < parse_ts(row["arrived_at"]):
            raise ValidationError(f"loading start {stamp} is before arrival {row['arrived_at']}")
        conn.execute(
            "UPDATE dock_appointments SET status = 'loading', loading_started_at = ? WHERE id = ?",
            (stamp, int(row["id"])),
        )
        _audit(
            conn,
            actor,
            "dock.appointment.loading",
            str(row["number"]),
            {"loading_started_at": stamp},
        )
        return appointment_dict(appointment_row(conn, str(row["number"])))


def complete(
    conn: sqlite3.Connection,
    number: str,
    *,
    departed_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record departure and settle detention past the booked window."""
    require_dock_schema(conn)
    stamp = _stamp(departed_at, field="departure time")
    with db_module.transaction(conn):
        row = _transition(conn, number, allowed=("checked_in", "loading"), verb="complete")
        if parse_ts(stamp) < parse_ts(row["arrived_at"]):
            raise ValidationError(f"departure {stamp} is before arrival {row['arrived_at']}")
        if row["loading_started_at"] and parse_ts(stamp) < parse_ts(row["loading_started_at"]):
            raise ValidationError(
                f"departure {stamp} is before loading start {row['loading_started_at']}"
            )
        conn.execute(
            "UPDATE dock_appointments SET status = 'completed', departed_at = ?, "
            "closed_at = ? WHERE id = ?",
            (stamp, now_ts(), int(row["id"])),
        )
        result = appointment_dict(appointment_row(conn, str(row["number"])))
        _audit(
            conn,
            actor,
            "dock.appointment.complete",
            str(row["number"]),
            {
                "departed_at": stamp,
                "detention_minutes": result["detention_minutes"],
                "detention_cents": result["detention_cents"],
            },
        )
        return result


def cancel(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str | None = None,
    actor: str | None = None,
) -> Record:
    """Cancel a booking that has not checked in, freeing the door."""
    require_dock_schema(conn)
    with db_module.transaction(conn):
        row = _transition(conn, number, allowed=("booked",), verb="cancel")
        conn.execute(
            "UPDATE dock_appointments SET status = 'cancelled', closed_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit(
            conn,
            actor,
            "dock.appointment.cancel",
            str(row["number"]),
            {"reason": optional_text(reason, field="reason")},
        )
        return appointment_dict(appointment_row(conn, str(row["number"])))


def mark_no_show(
    conn: sqlite3.Connection,
    number: str,
    *,
    as_of: str | None = None,
    actor: str | None = None,
) -> Record:
    """Declare a booked truck a no-show after window end plus grace."""
    require_dock_schema(conn)
    stamp = _stamp(as_of, field="as-of time")
    with db_module.transaction(conn):
        row = _transition(conn, number, allowed=("booked",), verb="be marked no-show")
        deadline = parse_ts(row["window_end"]) + timedelta(minutes=NO_SHOW_GRACE_MINUTES)
        if parse_ts(stamp) < deadline:
            raise StateError(
                f"appointment {row['number']} cannot be marked no-show before "
                f"{format_ts(deadline)} (window end plus {NO_SHOW_GRACE_MINUTES} "
                "minutes grace)"
            )
        conn.execute(
            "UPDATE dock_appointments SET status = 'no_show', closed_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit(
            conn,
            actor,
            "dock.appointment.no_show",
            str(row["number"]),
            {"as_of": stamp, "window_end": row["window_end"]},
        )
        return appointment_dict(appointment_row(conn, str(row["number"])))
