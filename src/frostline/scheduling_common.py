"""Shared scheduling records, lookups, and overlap guards.

Patterns, assignments, roster entries, requests, and reports all
present the same rows and judge the same clashes; those mechanics
live here once so each service module carries only its own rules.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, TypedDict

from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import format_ts, minutes_between, parse_ts
from frostline.validation import optional_text, require_code, require_positive_int

PATTERN_STATUSES = ("active", "retired")
DAY_KINDS = ("work", "rest")
ASSIGNMENT_STATUSES = ("active", "ended")
ENTRY_STATUSES = ("scheduled", "leave", "cancelled")
MAX_CYCLE_DAYS = 56
MAX_GENERATE_DAYS = 366
MAX_DURATION_MINUTES = 1440


class DecisionKwargs(TypedDict, total=False):
    """Who decided a swap/leave request, why, and the audit actor."""

    decided_by: str
    reason: str
    actor: str | None


class CancelKwargs(TypedDict, total=False):
    reason: str
    actor: str | None


def decision_texts(decided_by: str, reason: str) -> tuple[str, str]:
    """Validated decider/reason pair shared by swap and leave decisions."""
    return (
        optional_text(decided_by, field="decided by", max_length=80),
        optional_text(reason, field="reason"),
    )


def _day_record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "day_index": int(row["day_index"]),
        "kind": row["kind"],
        "start_minute": int(row["start_minute"]),
        "duration_minutes": int(row["duration_minutes"]),
        "break_minutes": int(row["break_minutes"]),
        "role": row["role"],
    }


def pattern_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    days = conn.execute(
        "SELECT * FROM scheduling_pattern_days WHERE pattern_id = ? ORDER BY day_index",
        (int(row["id"]),),
    ).fetchall()
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "name": row["name"],
        "cycle_days": int(row["cycle_days"]),
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
        "days": [_day_record(day) for day in days],
        "work_days_per_cycle": sum(1 for day in days if day["kind"] == "work"),
    }


def require_pattern(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a pattern by code or raise a typed not-found error."""
    normalized = require_code(code, field="pattern code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_patterns WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("scheduling pattern", normalized)
    return row


def assignment_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    worker = conn.execute(
        "SELECT code, name FROM labour_workers WHERE id = ?", (int(row["worker_id"]),)
    ).fetchone()
    pattern = conn.execute(
        "SELECT code FROM scheduling_patterns WHERE id = ?", (int(row["pattern_id"]),)
    ).fetchone()
    return {
        "id": int(row["id"]),
        "worker_code": worker["code"] if worker else "",
        "worker_name": worker["name"] if worker else "",
        "pattern_code": pattern["code"] if pattern else "",
        "starts_on": row["starts_on"],
        "ends_on": row["ends_on"],
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "ended_at": row["ended_at"],
        "ended_reason": row["ended_reason"],
    }


def require_assignment(conn: sqlite3.Connection, assignment_id: int) -> sqlite3.Row:
    clean_id = require_positive_int(assignment_id, field="assignment id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_assignments WHERE id = ?", (clean_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError("scheduling assignment", clean_id)
    return row


def entry_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    worker = conn.execute(
        "SELECT code, name FROM labour_workers WHERE id = ?", (int(row["worker_id"]),)
    ).fetchone()
    duration = minutes_between(parse_ts(row["starts_at"]), parse_ts(row["ends_at"]))
    return {
        "id": int(row["id"]),
        "assignment_id": int(row["assignment_id"]) if row["assignment_id"] is not None else None,
        "worker_code": worker["code"] if worker else "",
        "worker_name": worker["name"] if worker else "",
        "work_date": row["work_date"],
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "duration_minutes": duration,
        "break_minutes": int(row["break_minutes"]),
        "paid_minutes": duration - int(row["break_minutes"]),
        "role": row["role"],
        "status": row["status"],
        "leave_request_id": (
            int(row["leave_request_id"]) if row["leave_request_id"] is not None else None
        ),
        "note": row["note"],
        "created_at": row["created_at"],
        "cancelled_at": row["cancelled_at"],
        "cancelled_reason": row["cancelled_reason"],
    }


def require_entry(conn: sqlite3.Connection, entry_id: int) -> sqlite3.Row:
    clean_id = require_positive_int(entry_id, field="roster entry id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_roster_entries WHERE id = ?", (clean_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError("roster entry", clean_id)
    return row


def overlapping_entry(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    starts_at: str,
    ends_at: str,
    exclude_ids: Sequence[int] = (),
) -> sqlite3.Row | None:
    """A scheduled entry of this worker overlapping the window, if any."""
    clauses = "worker_id = ? AND status = 'scheduled' AND starts_at < ? AND ends_at > ?"
    params: list[object] = [worker_id, ends_at, starts_at]
    if exclude_ids:
        marks = ", ".join("?" for _ in exclude_ids)
        clauses += f" AND id NOT IN ({marks})"
        params.extend(exclude_ids)
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM scheduling_roster_entries WHERE {clauses} "  # noqa: S608
        "ORDER BY starts_at LIMIT 1",
        params,
    ).fetchone()
    return row


def approved_leave_covering(
    conn: sqlite3.Connection, *, worker_id: int, work_date: date
) -> sqlite3.Row | None:
    """The approved leave request covering one date, if any."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM scheduling_leave_requests WHERE worker_id = ? "
        "AND status = 'approved' AND starts_on <= ? AND ends_on >= ? "
        "ORDER BY starts_on LIMIT 1",
        (worker_id, work_date.isoformat(), work_date.isoformat()),
    ).fetchone()
    return row


def entry_window(work_date: date, start_minute: int, duration: int) -> tuple[str, str]:
    start = datetime.combine(work_date, time.min, tzinfo=parse_ts("2026-01-01T00:00:00Z").tzinfo)
    try:
        start += timedelta(minutes=start_minute)
        end = start + timedelta(minutes=duration)
    except OverflowError:
        raise ValidationError(
            f"roster entry on {work_date} runs past the end of the calendar"
        ) from None
    return format_ts(start), format_ts(end)


def worker_code(conn: sqlite3.Connection, worker_id: int) -> str:
    """A worker's code by id, empty when the row is gone."""
    row = conn.execute("SELECT code FROM labour_workers WHERE id = ?", (worker_id,)).fetchone()
    return str(row["code"]) if row else ""
