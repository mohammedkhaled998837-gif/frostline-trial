"""Workforce scheduling assignment lifecycle: assign and end.

Split from ``scheduling`` for size; assignment reads stay there,
and ``scheduling`` re-exports these names so callers see one
scheduling module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.labour import require_worker
from frostline.scheduling_common import (
    assignment_record,
    require_assignment,
    require_pattern,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_date

_audit_assignment = audit.entity_recorder("scheduling_assignment", "scheduling.assignment")


def assign_pattern(
    conn: sqlite3.Connection,
    worker_code: str,
    pattern_code: str,
    *,
    starts_on: str,
    ends_on: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Put an active worker on an active pattern from an anchor date."""
    require_scheduling_schema(conn)
    start = require_date(starts_on, field="assignment start")
    end = require_date(ends_on, field="assignment end") if ends_on is not None else None
    if end is not None and end < start:
        raise ValidationError(f"assignment end {end} is before its start {start}")
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot be rostered"
            )
        pattern = require_pattern(conn, pattern_code)
        if pattern["status"] != "active":
            raise StateError(f"pattern {pattern['code']} is retired and takes no assignments")
        clash = conn.execute(
            "SELECT id, starts_on, ends_on FROM scheduling_assignments "
            "WHERE worker_id = ? AND status = 'active' AND starts_on <= ? "
            "AND (ends_on = '' OR ends_on >= ?) ORDER BY starts_on LIMIT 1",
            (
                int(worker["id"]),
                end.isoformat() if end else "9999-12-31",
                start.isoformat(),
            ),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"worker {worker['code']} already has active assignment "
                f"{int(clash['id'])} from {clash['starts_on']}"
                + (f" to {clash['ends_on']}" if clash["ends_on"] else " (open-ended)")
                + " overlapping the requested window; end it first"
            )
        cursor = conn.execute(
            "INSERT INTO scheduling_assignments (worker_id, pattern_id, starts_on, "
            "ends_on, status, note, created_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (
                int(worker["id"]),
                int(pattern["id"]),
                start.isoformat(),
                end.isoformat() if end else "",
                clean_note,
                now_ts(),
            ),
        )
        assignment_id = int(cursor.lastrowid or 0)
        _audit_assignment(
            conn,
            actor,
            "create",
            assignment_id,
            {
                "worker_code": worker["code"],
                "pattern_code": pattern["code"],
                "starts_on": start.isoformat(),
                "ends_on": end.isoformat() if end else "",
            },
        )
        return assignment_record(conn, require_assignment(conn, assignment_id))


def end_assignment(
    conn: sqlite3.Connection,
    assignment_id: int,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """End an assignment; entries already generated are left standing.

    Cancelling published roster entries is an explicit per-entry
    decision, because people may already have planned around them.
    """
    require_scheduling_schema(conn)
    clean_reason = optional_text(reason, field="reason")
    with db_module.transaction(conn):
        row = require_assignment(conn, assignment_id)
        if row["status"] == "ended":
            return assignment_record(conn, row)
        conn.execute(
            "UPDATE scheduling_assignments SET status = 'ended', ended_at = ?, "
            "ended_reason = ? WHERE id = ?",
            (now_ts(), clean_reason, int(row["id"])),
        )
        _audit_assignment(conn, actor, "end", int(row["id"]), {"reason": clean_reason})
        return assignment_record(conn, require_assignment(conn, int(row["id"])))
