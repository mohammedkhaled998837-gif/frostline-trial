"""Dock door blackout windows.

A blackout is a recorded UTC window during which one dock door
must not take appointments: a seal replacement, a leveller repair,
a yard closure. Windows are half-open, so a blackout ending at
10:00 and a booking starting at 10:00 share the door cleanly,
while any true overlap between two active blackouts on the same
door is a conflict naming the window already there. Creating one
over appointments that already hold the door is refused unless
``allow_booked`` is passed, in which case they are reported on
the result and left alone. Cancelling keeps the row for history;
only active windows block the door. Booking enforces the same
rule from the other side: :func:`refuse_if_blacked_out` is called
inside the dock booking transaction, so a truck cannot be booked
into a blacked-out window either.

Cleaning and fail-closed presentation live in
:mod:`frostline.blackout_common`.
"""

from __future__ import annotations

import sqlite3
from functools import partial
from typing import Any

from frostline import audit
from frostline.blackout_common import (
    MAX_REASON,
    MAX_WINDOW_DAYS,
    STATUSES,
    _clashes_in,
    _clean_id,
    _clean_moment,
    _clean_reason,
    _clean_window,
    _door_windows_for,
    _judge_door_set,
    _lister,
    _present,
    _refuse_clash,
    _require_register_door,
    _update_clash_judge,
)
from frostline.blackout_schema import blackout_present, require_blackout_schema
from frostline.db import fetch_all, transaction
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidaypack_common import clean_actor
from frostline.holidays_common import _clean_bool
from frostline.schema_common import tables_present
from frostline.timeutil import creation_stamps, normalize_ts, now_ts
from frostline.validation import require_code

_HOLDING_STATUSES: tuple[str, ...] = ("booked", "checked_in", "loading")
_SELECT = "SELECT * FROM dock_door_blackouts"
_audit = audit.entity_recorder("dock_door_blackout", "blackout")

__all__ = [
    "MAX_REASON",
    "MAX_WINDOW_DAYS",
    "STATUSES",
    "cancel_blackout",
    "check_blackout",
    "check_window",
    "create_blackout",
    "get_blackout",
    "list_blackouts",
    "refuse_if_blacked_out",
    "update_blackout",
]


def _row(conn: sqlite3.Connection, blackout_id: int) -> sqlite3.Row:
    rows = fetch_all(conn, f"{_SELECT} WHERE id = ?", (blackout_id,))
    if not rows:
        raise NotFoundError("dock door blackout", blackout_id)
    return rows[0]


_door_windows = _door_windows_for(_SELECT, _present, _judge_door_set)
_listed = _lister(_SELECT, _present, _judge_door_set, STATUSES, "blackout status")


_require_door = partial(_require_register_door, takes_no_new="takes no new blackouts")


def _blackout_clashes(
    conn: sqlite3.Connection, door_code: str, start: str, end: str, *, exclude_id: int = 0
) -> list[dict[str, Any]]:
    return _clashes_in(_door_windows(conn, door_code), start, end, "active", exclude_id)


def _appointment_clashes(
    conn: sqlite3.Connection, door_code: str, start: str, end: str
) -> list[dict[str, Any]]:
    """Appointments still holding the door inside the window.

    Every holding appointment on the door is judged before the
    overlap test: a corrupt stored window must fail closed, not
    slip past a text comparison and read as no clash.
    """
    if not tables_present(conn, ("dock_doors", "dock_appointments")):
        return []
    placeholders = ", ".join("?" for _ in _HOLDING_STATUSES)
    rows = fetch_all(
        conn,
        "SELECT a.number, a.status, a.window_start, a.window_end "  # noqa: S608
        "FROM dock_appointments a JOIN dock_doors d ON d.id = a.door_id "
        f"WHERE d.code = ? COLLATE NOCASE AND a.status IN ({placeholders}) "
        "ORDER BY a.window_start, a.number",
        (door_code, *_HOLDING_STATUSES),
    )
    clashes: list[dict[str, Any]] = []
    for row in rows:
        try:
            canonical = (
                normalize_ts(row["window_start"], field="window start") == row["window_start"]
                and normalize_ts(row["window_end"], field="window end") == row["window_end"]
                and row["window_end"] > row["window_start"]
            )
        except (TypeError, ValidationError, OverflowError):
            canonical = False
        if not canonical:
            raise DatabaseError(
                f"dock appointment {row['number']} is incoherent: its window is not canonical"
            )
        if row["window_start"] < end and row["window_end"] > start:
            clashes.append(
                {
                    "number": row["number"],
                    "status": row["status"],
                    "window_start": row["window_start"],
                    "window_end": row["window_end"],
                }
            )
    return clashes


def _refuse_booked(
    conn: sqlite3.Connection, door_code: str, start: str, end: str, *, allow_booked: bool
) -> list[dict[str, Any]]:
    """Report booked appointments in the window; refuse unless allowed.

    Shared with door maintenance, whose windows judge bookings the
    same way; the wording names no domain, so it lives here once.
    """
    booked = _appointment_clashes(conn, door_code, start, end)
    if booked and not allow_booked:
        first = booked[0]
        raise ConflictError(
            f"dock door {door_code} still holds {len(booked)} appointment(s) in that "
            f"window (first {first['number']} from {first['window_start']} to "
            f"{first['window_end']}); reschedule them first or allow booked appointments"
        )
    return booked


_refuse_clashes = partial(_refuse_clash, _blackout_clashes, _refuse_booked, "reason")


_judge_update = _update_clash_judge(
    _require_door, _refuse_clashes, _appointment_clashes, require_door_when_unmoved=False
)


def refuse_if_blacked_out(
    conn: sqlite3.Connection, door_code: str, starts_at: str, ends_at: str
) -> None:
    """Refuse a proposed booking window that overlaps a blackout.

    Called inside the dock booking transaction. A database from
    before the blackouts migration has no table and books as
    before; when the table exists its rows are judged fail-closed,
    so a corrupt blackout blocks booking rather than vanishing.
    ``starts_at``/``ends_at`` are canonical UTC timestamps.
    """
    if not blackout_present(conn):
        return
    clashes = _blackout_clashes(conn, door_code, starts_at, ends_at)
    if clashes:
        first = clashes[0]
        raise ConflictError(
            f"dock door {door_code} is blacked out from {first['starts_at']} "
            f"to {first['ends_at']} ({first['reason']}); "
            "it takes no appointments in that window"
        )


def create_blackout(
    conn: sqlite3.Connection,
    door_code: str,
    starts_at: str,
    ends_at: str,
    reason: str,
    *,
    allow_booked: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record a blackout window on one door (see module docstring)."""
    require_blackout_schema(conn)
    cleaned_door = require_code(door_code, field="door code")
    start, end = _clean_window(starts_at, ends_at)
    cleaned_reason = _clean_reason(reason)
    cleaned_allow = _clean_bool(allow_booked, field="allow_booked")
    cleaned_actor = clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        _require_door(conn, cleaned_door, for_write=True)
        booked = _refuse_clashes(conn, cleaned_door, start, end, allow_booked=cleaned_allow)
        cursor = conn.execute(
            "INSERT INTO dock_door_blackouts (door_code, starts_at, ends_at, reason, "
            "status, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                cleaned_door,
                start,
                end,
                cleaned_reason,
                *creation_stamps(created, cleaned_actor),
            ),
        )
        blackout_id = int(cursor.lastrowid or 0)
        detail = {
            "door_code": cleaned_door,
            "starts_at": start,
            "ends_at": end,
            "reason": cleaned_reason,
            "appointment_conflicts": len(booked),
        }
        _audit(conn, cleaned_actor, "created", f"{cleaned_door}/{blackout_id}", detail)
        shown = _present(_row(conn, blackout_id))
    return {**shown, "appointment_conflicts": booked}


def get_blackout(conn: sqlite3.Connection, blackout_id: int) -> dict[str, Any]:
    """One blackout by id, active or cancelled."""
    require_blackout_schema(conn)
    shown = _present(_row(conn, _clean_id(blackout_id)))
    _door_windows(conn, shown["door_code"])
    return shown


def list_blackouts(
    conn: sqlite3.Connection,
    *,
    door_code: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Blackouts in window order, optionally filtered.

    ``since``/``until`` keep windows overlapping that half-open
    range; either bound may stand alone.
    """
    require_blackout_schema(conn)
    return _listed(conn, (door_code, status, since, until, limit, offset))


def update_blackout(
    conn: sqlite3.Connection,
    blackout_id: int,
    *,
    starts_at: str | None = None,
    ends_at: str | None = None,
    reason: str | None = None,
    allow_booked: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move or reword an active blackout; ``None`` keeps a field.

    A moved window is re-judged exactly as at creation; a no-op
    writes no audit and reports ``changed: []``. Rewording alone
    is not a new blackout, so it stays allowed on a retired door
    (as cancelling does) and still reports the appointments the
    window holds.
    """
    require_blackout_schema(conn)
    cleaned_id = _clean_id(blackout_id)
    cleaned_allow = _clean_bool(allow_booked, field="allow_booked")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        _door_windows(conn, before["door_code"])
        if before["status"] != "active":
            raise StateError(f"dock door blackout {cleaned_id} is cancelled and cannot change")
        start, end = _clean_window(
            starts_at if starts_at is not None else before["starts_at"],
            ends_at if ends_at is not None else before["ends_at"],
        )
        cleaned_reason = _clean_reason(reason) if reason is not None else before["reason"]
        after = {**before, "starts_at": start, "ends_at": end, "reason": cleaned_reason}
        changed = [
            field for field in ("starts_at", "ends_at", "reason") if before[field] != after[field]
        ]
        booked = _judge_update(
            conn, before["door_code"], start, end, changed, cleaned_id, cleaned_allow
        )
        if not changed:
            return {**before, "changed": [], "appointment_conflicts": booked}
        conn.execute(
            "UPDATE dock_door_blackouts SET starts_at = ?, ends_at = ?, reason = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (start, end, cleaned_reason, now_ts(), cleaned_actor, cleaned_id),
        )
        detail = {"door_code": before["door_code"], "changed": changed}
        _audit(conn, cleaned_actor, "updated", f"{before['door_code']}/{cleaned_id}", detail)
        shown = _present(_row(conn, cleaned_id))
    return {**shown, "changed": changed, "appointment_conflicts": booked}


def cancel_blackout(
    conn: sqlite3.Connection, blackout_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Cancel a blackout, keeping the row for history.

    Cancelling twice is a no-op that writes no second audit entry.
    """
    require_blackout_schema(conn)
    cleaned_id = _clean_id(blackout_id)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        _door_windows(conn, before["door_code"])
        if before["status"] == "cancelled":
            return {**before, "changed": []}
        cancelled = now_ts()
        conn.execute(
            "UPDATE dock_door_blackouts SET status = 'cancelled', cancelled_at = ?, "
            "cancelled_by = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (cancelled, cleaned_actor, cancelled, cleaned_actor, cleaned_id),
        )
        detail = {"door_code": before["door_code"], "reason": before["reason"]}
        _audit(conn, cleaned_actor, "cancelled", f"{before['door_code']}/{cleaned_id}", detail)
        shown = _present(_row(conn, cleaned_id))
    return {**shown, "changed": ["status"]}


def check_blackout(
    conn: sqlite3.Connection, door_code: str, at: str | None = None
) -> dict[str, Any]:
    """Is the door blacked out at an instant (default: now)?"""
    require_blackout_schema(conn)
    cleaned_door = require_code(door_code, field="door code")
    moment = _clean_moment(at, field="at") if at is not None else now_ts()
    _require_door(conn, cleaned_door, for_write=False)
    covering = [
        window
        for window in _door_windows(conn, cleaned_door)
        if window["status"] == "active" and window["starts_at"] <= moment < window["ends_at"]
    ]
    return {
        "door_code": cleaned_door,
        "at": moment,
        "blacked_out": bool(covering),
        "blackouts": covering,
    }


def check_window(
    conn: sqlite3.Connection, door_code: str, starts_at: str, ends_at: str
) -> dict[str, Any]:
    """Would a proposed window fit the door? Nothing is written."""
    require_blackout_schema(conn)
    cleaned_door = require_code(door_code, field="door code")
    start, end = _clean_window(starts_at, ends_at)
    _require_door(conn, cleaned_door, for_write=False)
    blackouts = _blackout_clashes(conn, cleaned_door, start, end)
    booked = _appointment_clashes(conn, cleaned_door, start, end)
    return {
        "door_code": cleaned_door,
        "starts_at": start,
        "ends_at": end,
        "available": not blackouts and not booked,
        "blackouts": blackouts,
        "appointments": booked,
    }
