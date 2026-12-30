"""Expanding assignment patterns into concrete roster entries.

Split out of :mod:`frostline.scheduling_roster`, which re-exports
:func:`generate_roster` so callers keep one entry point. Generation
is idempotent per assignment and date, skips rest days, names
overlaps as conflicts instead of failing the whole range, and marks
days covered by approved leave as ``leave`` entries linked to the
request. See ``scheduling`` for the full semantics.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.scheduling_common import (
    MAX_GENERATE_DAYS,
    approved_leave_covering,
    entry_record,
    entry_window,
    overlapping_entry,
    require_assignment,
    require_entry,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import require_date, require_period

__all__ = ["generate_roster"]


def generate_roster(
    conn: sqlite3.Connection,
    assignment_id: int,
    *,
    period_start: str,
    period_end: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Expand an assignment's pattern into explicit roster entries.

    Idempotent: dates already generated for this assignment are
    skipped, as are rest days. A work day that would overlap
    another scheduled entry of the worker is skipped and named in
    ``conflicts`` rather than failing the whole range, so one clash
    does not block publishing the rest of the month. A day covered
    by approved leave is created marked ``leave``.
    """
    require_scheduling_schema(conn)
    start, end = require_period(
        period_start, period_end, max_days=MAX_GENERATE_DAYS, max_label="roster generation"
    )
    with db_module.transaction(conn):
        assignment = require_assignment(conn, assignment_id)
        if assignment["status"] != "active":
            raise StateError(
                f"assignment {int(assignment['id'])} has ended and generates no roster"
            )
        pattern = conn.execute(
            "SELECT * FROM scheduling_patterns WHERE id = ?", (int(assignment["pattern_id"]),)
        ).fetchone()
        if pattern["status"] != "active":
            raise StateError(f"pattern {pattern['code']} is retired and generates no roster")
        worker = conn.execute(
            "SELECT * FROM labour_workers WHERE id = ?", (int(assignment["worker_id"]),)
        ).fetchone()
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot be rostered"
            )
        anchor = require_date(assignment["starts_on"], field="assignment start")
        if start < anchor:
            raise ValidationError(
                f"roster period starts {start}, before the assignment anchor {anchor}"
            )
        if assignment["ends_on"] and end > require_date(
            assignment["ends_on"], field="assignment end"
        ):
            raise ValidationError(
                f"roster period ends {end}, after the assignment end {assignment['ends_on']}"
            )
        days = {
            int(row["day_index"]): row
            for row in conn.execute(
                "SELECT * FROM scheduling_pattern_days WHERE pattern_id = ?",
                (int(pattern["id"]),),
            ).fetchall()
        }
        created: list[dict[str, Any]] = []
        rest_days = 0
        already = 0
        on_leave = 0
        conflicts: list[dict[str, Any]] = []
        for offset in range((end - start).days + 1):
            current = start + timedelta(days=offset)
            spec = days[(current - anchor).days % int(pattern["cycle_days"])]
            if spec["kind"] == "rest":
                rest_days += 1
                continue
            existing = conn.execute(
                "SELECT id FROM scheduling_roster_entries "
                "WHERE assignment_id = ? AND work_date = ?",
                (int(assignment["id"]), current.isoformat()),
            ).fetchone()
            if existing is not None:
                already += 1
                continue
            starts_at, ends_at = entry_window(
                current, int(spec["start_minute"]), int(spec["duration_minutes"])
            )
            leave = approved_leave_covering(conn, worker_id=int(worker["id"]), work_date=current)
            if leave is None:
                clash = overlapping_entry(
                    conn, worker_id=int(worker["id"]), starts_at=starts_at, ends_at=ends_at
                )
                if clash is not None:
                    conflicts.append(
                        {
                            "work_date": current.isoformat(),
                            "clashing_entry_id": int(clash["id"]),
                            "clashing_starts_at": clash["starts_at"],
                            "clashing_ends_at": clash["ends_at"],
                        }
                    )
                    continue
            cursor = conn.execute(
                "INSERT INTO scheduling_roster_entries (assignment_id, worker_id, "
                "work_date, starts_at, ends_at, break_minutes, role, status, "
                "leave_request_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(assignment["id"]),
                    int(worker["id"]),
                    current.isoformat(),
                    starts_at,
                    ends_at,
                    int(spec["break_minutes"]),
                    spec["role"],
                    "leave" if leave is not None else "scheduled",
                    int(leave["id"]) if leave is not None else None,
                    now_ts(),
                ),
            )
            if leave is not None:
                on_leave += 1
            created.append(entry_record(conn, require_entry(conn, int(cursor.lastrowid or 0))))
        audit.record(
            conn,
            actor,
            "scheduling.roster.generate",
            "scheduling_assignment",
            int(assignment["id"]),
            {
                "worker_code": worker["code"],
                "pattern_code": pattern["code"],
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
                "created": len(created),
                "conflicts": len(conflicts),
            },
        )
        return {
            "assignment_id": int(assignment["id"]),
            "worker_code": worker["code"],
            "pattern_code": pattern["code"],
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "created_count": len(created),
            "rest_days": rest_days,
            "already_generated": already,
            "on_leave": on_leave,
            "conflicts": conflicts,
            "entries": created,
        }
