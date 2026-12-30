"""Labour task records: presentation, lookup, numbering, windows.

Split out of :mod:`frostline.labour_tasks`, which keeps creation
and listing and re-exports these helpers so callers keep one
import. The lifecycle transitions in
:mod:`frostline.labour_task_lifecycle` build on the same record
shape, lookup, and window-clash guard defined here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError
from frostline.numbering import next_document_number
from frostline.validation import require_positive_int


def task_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """Present one task row with its assignee codes resolved."""
    worker_code = ""
    if row["worker_id"] is not None:
        worker = conn.execute(
            "SELECT code FROM labour_workers WHERE id = ?", (int(row["worker_id"]),)
        ).fetchone()
        worker_code = worker["code"] if worker else ""
    return {
        "id": int(row["id"]),
        "number": row["number"],
        "kind": row["kind"],
        "title": row["title"],
        "reference_kind": row["reference_kind"],
        "reference_code": row["reference_code"],
        "planned_minutes": int(row["planned_minutes"]),
        "priority": row["priority"],
        "status": row["status"],
        "worker_code": worker_code,
        "shift_id": int(row["shift_id"]) if row["shift_id"] is not None else None,
        "window_start": row["window_start"],
        "window_end": row["window_end"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "actual_minutes": (
            int(row["actual_minutes"]) if row["actual_minutes"] is not None else None
        ),
        "note": row["note"],
        "created_at": row["created_at"],
    }


def require_task(conn: sqlite3.Connection, task_id: int) -> sqlite3.Row:
    """Fetch a task by id or raise a typed not-found error."""
    clean_id = require_positive_int(task_id, field="task id")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM labour_tasks WHERE id = ?", (clean_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError("task", clean_id)
    return row


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``TASK-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="TASK", table="labour_tasks")


def _window_clash(
    conn: sqlite3.Connection,
    *,
    worker_id: int,
    task_id: int,
    window_start: str,
    window_end: str,
) -> sqlite3.Row | None:
    if not window_start:
        return None
    row: sqlite3.Row | None = conn.execute(
        "SELECT id, number, window_start, window_end FROM labour_tasks "
        "WHERE worker_id = ? AND id <> ? "
        "AND status IN ('assigned', 'in_progress') "
        "AND window_start <> '' AND window_start < ? AND window_end > ? "
        "ORDER BY window_start LIMIT 1",
        (worker_id, task_id, window_end, window_start),
    ).fetchone()
    return row
