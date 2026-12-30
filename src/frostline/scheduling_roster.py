"""Roster entries: concrete planned shifts for workers.

Ad-hoc entries refuse clashes outright: they are deliberate one-off
decisions. Expanding assignment patterns into entries lives in
:mod:`frostline.scheduling_roster_generation` and is re-exported
here so callers keep one entry point. See ``scheduling`` for the
full semantics.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.labour import require_worker, worker_filter
from frostline.scheduling_common import (
    ENTRY_STATUSES,
    MAX_DURATION_MINUTES,
    approved_leave_covering,
    entry_record,
    entry_window,
    overlapping_entry,
    require_entry,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_date,
    require_int_range,
    where_clause,
)

__all__ = [
    "add_roster_entry",
    "cancel_roster_entry",
    "generate_roster",
    "get_roster_entry",
    "list_roster_entries",
]


def get_roster_entry(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return entry_record(conn, require_entry(conn, entry_id))


def list_roster_entries(
    conn: sqlite3.Connection,
    *,
    worker_code: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Roster entries by work date window, oldest first."""
    require_scheduling_schema(conn)
    capped = capped_limit(limit, maximum=2000)
    clauses: list[str] = []
    params: list[object] = []
    worker_filter(conn, clauses, params, worker_code)
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, ENTRY_STATUSES, field="status"))
    if since is not None:
        clauses.append("work_date >= ?")
        params.append(require_date(since, field="since").isoformat())
    if until is not None:
        clauses.append("work_date <= ?")
        params.append(require_date(until, field="until").isoformat())
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM scheduling_roster_entries {where} "  # noqa: S608
        "ORDER BY starts_at, id LIMIT ?",
        params,
    ).fetchall()
    return [entry_record(conn, row) for row in rows]


def add_roster_entry(
    conn: sqlite3.Connection,
    worker_code: str,
    *,
    work_date: str,
    start_minute: int,
    duration_minutes: int,
    break_minutes: int = 0,
    role: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Add one ad-hoc roster entry outside any pattern.

    Refused when it overlaps a scheduled entry or falls inside
    approved leave: an ad-hoc entry is a deliberate decision, so a
    clash is the operator's to resolve, not to skip silently.
    """
    require_scheduling_schema(conn)
    day = require_date(work_date, field="work date")
    start = require_int_range(start_minute, field="start minute", minimum=0, maximum=1439)
    duration = require_int_range(
        duration_minutes, field="duration minutes", minimum=1, maximum=MAX_DURATION_MINUTES
    )
    breaks = require_int_range(
        break_minutes, field="break minutes", minimum=0, maximum=MAX_DURATION_MINUTES
    )
    if breaks >= duration:
        raise ValidationError(
            f"break minutes ({breaks}) must be less than the duration ({duration} minutes)"
        )
    clean_role = optional_text(role, field="role", max_length=80)
    clean_note = optional_text(note, field="note")
    starts_at, ends_at = entry_window(day, start, duration)
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot be rostered"
            )
        leave = approved_leave_covering(conn, worker_id=int(worker["id"]), work_date=day)
        if leave is not None:
            raise ConflictError(
                f"worker {worker['code']} is on approved leave {leave['number']} "
                f"on {day.isoformat()}; cancel the leave or pick another day"
            )
        clash = overlapping_entry(
            conn, worker_id=int(worker["id"]), starts_at=starts_at, ends_at=ends_at
        )
        if clash is not None:
            raise ConflictError(
                f"worker {worker['code']} already has roster entry {int(clash['id'])} "
                f"from {clash['starts_at']} to {clash['ends_at']} overlapping "
                "the requested window"
            )
        cursor = conn.execute(
            "INSERT INTO scheduling_roster_entries (assignment_id, worker_id, work_date, "
            "starts_at, ends_at, break_minutes, role, status, note, created_at) "
            "VALUES (NULL, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
            (
                int(worker["id"]),
                day.isoformat(),
                starts_at,
                ends_at,
                breaks,
                clean_role,
                clean_note,
                now_ts(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        audit.record(
            conn,
            actor,
            "scheduling.roster.add",
            "scheduling_roster_entry",
            entry_id,
            {"worker_code": worker["code"], "work_date": day.isoformat()},
        )
        return entry_record(conn, require_entry(conn, entry_id))


def cancel_roster_entry(
    conn: sqlite3.Connection,
    entry_id: int,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel one scheduled entry, with a reason for the record."""
    require_scheduling_schema(conn)
    clean_reason = optional_text(reason, field="reason")
    with db_module.transaction(conn):
        row = require_entry(conn, entry_id)
        if row["status"] == "cancelled":
            return entry_record(conn, row)
        if row["status"] == "leave":
            raise StateError(
                f"roster entry {int(row['id'])} is covered by approved leave; "
                "cancel the leave request instead"
            )
        conn.execute(
            "UPDATE scheduling_roster_entries SET status = 'cancelled', "
            "cancelled_at = ?, cancelled_reason = ? WHERE id = ? AND status = 'scheduled'",
            (now_ts(), clean_reason, int(row["id"])),
        )
        audit.record(
            conn,
            actor,
            "scheduling.roster.cancel",
            "scheduling_roster_entry",
            int(row["id"]),
            {"reason": clean_reason},
        )
        return entry_record(conn, require_entry(conn, int(row["id"])))


# Pattern expansion lives in ``scheduling_roster_generation`` (split
# for size); re-exported here so callers see one roster module.
from frostline.scheduling_roster_generation import generate_roster  # noqa: E402
