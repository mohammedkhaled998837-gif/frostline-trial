"""Planned dock door maintenance windows.

A maintenance window is planned work on one dock door -- a leveller
overhaul, a door-curtain refit, a sensor swap -- during which the
door must not take appointments, exactly as a blackout blocks it.
The difference is the story: the work, the contractor, and the
work-order reference, plus a lifecycle blackouts do not have. A
window is ``scheduled`` until ``completed`` (freeing the rest of
the window when the crew finishes early) or ``cancelled``; both
endings keep the row for history and neither blocks the door.

Windows are half-open; any true overlap between two scheduled
windows on one door conflicts, naming the work already planned.
Scheduling over appointments holding the door is refused unless
``allow_booked`` is passed, in which case they are reported and
left alone; that judgement is shared with blackouts. Booking
enforces the rule through :func:`refuse_if_under_maintenance`,
called in the dock booking transaction beside the blackout check.

Cleaning and fail-closed presentation live in
:mod:`frostline.doormaint_common`.
"""

from __future__ import annotations

import sqlite3
from functools import partial
from typing import Any

from frostline import audit
from frostline.blackout import _appointment_clashes, _refuse_booked
from frostline.blackout_common import (
    _clashes_in,
    _clean_moment,
    _door_windows_for,
    _lister,
    _refuse_clash,
    _require_register_door,
    _update_clash_judge,
)
from frostline.db import fetch_all, transaction
from frostline.doormaint_common import (
    FIELDS,
    MAX_CONTRACTOR,
    MAX_WINDOW_DAYS,
    MAX_WORK,
    STATUSES,
    _clean_contractor,
    _clean_id,
    _clean_window,
    _clean_work,
    _clean_work_order,
    _present,
)
from frostline.doormaint_common import _judge_door_set as _judge_set
from frostline.doormaint_schema import doormaint_present, require_doormaint_schema
from frostline.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidaypack_common import clean_actor
from frostline.holidays_common import _clean_bool
from frostline.timeutil import creation_stamps, now_ts
from frostline.validation import require_code

Connection = sqlite3.Connection
_SELECT = "SELECT * FROM dock_door_maintenance_windows"
_audit = audit.entity_recorder("dock_door_maintenance", "door_maintenance")

__all__ = [
    "FIELDS",
    "MAX_CONTRACTOR",
    "MAX_WINDOW_DAYS",
    "MAX_WORK",
    "STATUSES",
    "cancel_window",
    "check_maintenance",
    "complete_window",
    "create_window",
    "get_window",
    "list_windows",
    "refuse_if_under_maintenance",
    "update_window",
]


def _row(conn: Connection, window_id: int) -> sqlite3.Row:
    rows = fetch_all(conn, f"{_SELECT} WHERE id = ?", (window_id,))
    if not rows:
        raise NotFoundError("dock door maintenance window", window_id)
    return rows[0]


_door_windows = _door_windows_for(_SELECT, _present, _judge_set)

_require_door = partial(_require_register_door, takes_no_new="takes no new maintenance")
_listed = _lister(_SELECT, _present, _judge_set, STATUSES, "maintenance status", _require_door)


def _window_clashes(
    conn: Connection, door_code: str, start: str, end: str, *, exclude_id: int = 0
) -> list[dict[str, Any]]:
    return _clashes_in(_door_windows(conn, door_code), start, end, "scheduled", exclude_id)


_refuse_clashes = partial(_refuse_clash, _window_clashes, _refuse_booked, "work")


_judge_update = _update_clash_judge(
    _require_door, _refuse_clashes, _appointment_clashes, require_door_when_unmoved=True
)


def refuse_if_under_maintenance(
    conn: Connection, door_code: str, starts_at: str, ends_at: str
) -> None:
    """Refuse a proposed booking window that overlaps maintenance.

    Called inside the dock booking transaction, beside the blackout
    check. A database from before the door-maintenance migration has
    no table and books as before; when the table exists its rows are
    judged fail-closed, so corrupt stored maintenance blocks booking
    rather than vanishing. The door code and bounds are judged and
    canonicalised here, so an offset-form bound cannot slip past
    the stored UTC windows on a text comparison.
    """
    if not doormaint_present(conn):
        return
    cleaned_door = require_code(door_code, field="door code")
    start = _clean_moment(starts_at, field="booking start")
    end = _clean_moment(ends_at, field="booking end")
    if end <= start:
        raise ValidationError(f"booking end {end} must be after booking start {start}")
    clashes = _window_clashes(conn, cleaned_door, start, end)
    if clashes:
        first = clashes[0]
        raise ConflictError(
            f"dock door {cleaned_door} is under maintenance from {first['starts_at']} "
            f"to {first['ends_at']} ({first['work']}); "
            "it takes no appointments in that window"
        )


def create_window(
    conn: Connection,
    door_code: str,
    starts_at: str,
    ends_at: str,
    work: str,
    *,
    contractor: str | None = None,
    work_order: str | None = None,
    allow_booked: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Schedule a maintenance window on one door (see module docstring)."""
    require_doormaint_schema(conn)
    cleaned_door = require_code(door_code, field="door code")
    start, end = _clean_window(starts_at, ends_at)
    cleaned = {
        "work": _clean_work(work),
        "contractor": _clean_contractor(contractor),
        "work_order": _clean_work_order(work_order),
    }
    cleaned_allow = _clean_bool(allow_booked, field="allow_booked")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        _require_door(conn, cleaned_door, for_write=True)
        booked = _refuse_clashes(conn, cleaned_door, start, end, allow_booked=cleaned_allow)
        cursor = conn.execute(
            "INSERT INTO dock_door_maintenance_windows (door_code, starts_at, ends_at, "
            "work, contractor, work_order, status, created_at, created_by, "
            "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?)",
            (
                cleaned_door,
                start,
                end,
                cleaned["work"],
                cleaned["contractor"],
                cleaned["work_order"],
                *creation_stamps(now_ts(), cleaned_actor),
            ),
        )
        window_id = int(cursor.lastrowid or 0)
        detail = {
            "door_code": cleaned_door,
            "starts_at": start,
            "ends_at": end,
            **cleaned,
            "appointment_conflicts": len(booked),
        }
        _audit(conn, cleaned_actor, "created", f"{cleaned_door}/{window_id}", detail)
        shown = _present(_row(conn, window_id))
    return {**shown, "appointment_conflicts": booked}


def get_window(conn: Connection, window_id: int) -> dict[str, Any]:
    """One maintenance window by id, whatever its status."""
    require_doormaint_schema(conn)
    shown = _present(_row(conn, _clean_id(window_id)))
    _door_windows(conn, shown["door_code"])
    _require_door(conn, shown["door_code"], for_write=False)
    return shown


def list_windows(
    conn: Connection,
    *,
    door_code: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Windows in order, filtered; filters judged before stored rows."""
    require_doormaint_schema(conn)
    return _listed(conn, (door_code, status, since, until, limit, offset))


def update_window(
    conn: Connection,
    window_id: int,
    *,
    starts_at: str | None = None,
    ends_at: str | None = None,
    work: str | None = None,
    contractor: str | None = None,
    work_order: str | None = None,
    allow_booked: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reschedule or reword a scheduled window; ``None`` keeps a field.

    Empty contractor/work order clears it; a moved window is
    re-judged as at scheduling; rewording stays allowed on a
    retired door and still reports appointments held.
    """
    require_doormaint_schema(conn)
    cleaned_id = _clean_id(window_id)
    cleaned_allow = _clean_bool(allow_booked, field="allow_booked")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        _door_windows(conn, before["door_code"])
        if before["status"] != "scheduled":
            raise StateError(
                f"dock door maintenance window {cleaned_id} is {before['status']} and cannot change"
            )
        start, end = _clean_window(
            starts_at if starts_at is not None else before["starts_at"],
            ends_at if ends_at is not None else before["ends_at"],
        )
        after = {
            **before,
            "starts_at": start,
            "ends_at": end,
            "work": _clean_work(work) if work is not None else before["work"],
            "contractor": (
                _clean_contractor(contractor) if contractor is not None else before["contractor"]
            ),
            "work_order": (
                _clean_work_order(work_order) if work_order is not None else before["work_order"]
            ),
        }
        fields = ("starts_at", "ends_at", "work", "contractor", "work_order")
        changed = [field for field in fields if before[field] != after[field]]
        booked = _judge_update(
            conn, before["door_code"], start, end, changed, cleaned_id, cleaned_allow
        )
        if not changed:
            return {**before, "changed": [], "appointment_conflicts": booked}
        conn.execute(
            "UPDATE dock_door_maintenance_windows SET starts_at = ?, ends_at = ?, "
            "work = ?, contractor = ?, work_order = ?, updated_at = ?, "
            "updated_by = ? WHERE id = ?",
            (
                start,
                end,
                after["work"],
                after["contractor"],
                after["work_order"],
                now_ts(),
                cleaned_actor,
                cleaned_id,
            ),
        )
        detail = {"door_code": before["door_code"], "changed": changed}
        _audit(conn, cleaned_actor, "updated", f"{before['door_code']}/{cleaned_id}", detail)
        shown = _present(_row(conn, cleaned_id))
    return {**shown, "changed": changed, "appointment_conflicts": booked}


def _close_window(
    conn: Connection, window_id: int, *, status: str, actor: str | None
) -> dict[str, Any]:
    """Complete or cancel a scheduled window, keeping its history.

    Same-way re-close is a no-op; the other way is refused.
    Closing an orphan window stays open as the repair path, and
    closing one of an overlapping scheduled set repairs that set,
    so only the window being closed is judged here -- the set
    judgement would trap the very rows it reports.
    """
    require_doormaint_schema(conn)
    cleaned_id = _clean_id(window_id)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        before = _present(_row(conn, cleaned_id))
        if before["status"] == status:
            return {**before, "changed": []}
        if before["status"] != "scheduled":
            raise StateError(
                f"dock door maintenance window {cleaned_id} is {before['status']} "
                f"and cannot become {status}"
            )
        closed = now_ts()
        conn.execute(
            "UPDATE dock_door_maintenance_windows SET status = ?, closed_at = ?, "
            "closed_by = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (status, closed, cleaned_actor, closed, cleaned_actor, cleaned_id),
        )
        detail = {"door_code": before["door_code"], "work": before["work"]}
        _audit(conn, cleaned_actor, status, f"{before['door_code']}/{cleaned_id}", detail)
        shown = _present(_row(conn, cleaned_id))
    return {**shown, "changed": ["status"]}


def complete_window(
    conn: Connection, window_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Mark the work done; the rest of the window frees the door."""
    return _close_window(conn, window_id, status="completed", actor=actor)


def cancel_window(conn: Connection, window_id: int, *, actor: str | None = None) -> dict[str, Any]:
    """Call the work off, keeping the row for history."""
    return _close_window(conn, window_id, status="cancelled", actor=actor)


def check_maintenance(conn: Connection, door_code: str, at: str | None = None) -> dict[str, Any]:
    """Is the door under scheduled maintenance at an instant (default: now)?"""
    require_doormaint_schema(conn)
    cleaned_door = require_code(door_code, field="door code")
    moment = _clean_moment(at, field="at") if at is not None else now_ts()
    _require_door(conn, cleaned_door, for_write=False)
    covering = [
        w
        for w in _door_windows(conn, cleaned_door)
        if w["status"] == "scheduled" and w["starts_at"] <= moment < w["ends_at"]
    ]
    return {
        "door_code": cleaned_door,
        "at": moment,
        "under_maintenance": bool(covering),
        "windows": covering,
    }
