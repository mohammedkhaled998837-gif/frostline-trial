"""Labour tasks: assignment and completion against workers/shifts.

A task is one piece of warehouse work — receive a trailer, pick an
order, count a location — with a planned duration and an optional
window it must happen in. Lifecycle::

    open -> assigned -> in_progress -> done
      \\        |             (cancelled from open/assigned only)
       +--------+-> cancelled

Assignment semantics:

- Only an **active** worker can be assigned, and a named shift must
  belong to that worker. When the task carries a window and a shift
  is named, the shift must cover the whole window.
- A worker's windowed tasks cannot overlap: assigning a windowed
  task that overlaps another assigned or in-progress windowed task
  for the same worker is refused. Adjacent windows (one ends as the
  next starts) are fine.
- A worker can have at most one task **in progress** at a time —
  starting a second while one is running is the double-booking this
  domain exists to prevent.
- Completion records actual minutes (given, or derived from the
  started/completed timestamps) so planned-vs-actual reporting is
  honest. Backfilled completion timestamps are accepted, future
  ones are not.

Every guard is re-judged inside the write transaction from the rows
as they stand, so two dispatchers assigning at once cannot both win.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.labour import worker_filter
from frostline.labour_schema import require_labour_schema
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
    where_clause,
)

TASK_KINDS = ("receive", "pick", "count", "inspect", "temper", "other")
TASK_PRIORITIES = ("low", "normal", "high", "urgent")
TASK_STATUSES = ("open", "assigned", "in_progress", "done", "cancelled")
REFERENCE_KINDS = ("receipt", "order", "count", "transfer", "manual")
MAX_PLANNED_MINUTES = 7 * 24 * 60

_audit = audit.entity_recorder("task", "labour.task")

__all__ = [
    "REFERENCE_KINDS",
    "TASK_KINDS",
    "TASK_PRIORITIES",
    "TASK_STATUSES",
    "assign_task",
    "cancel_task",
    "complete_task",
    "create_task",
    "get_task",
    "list_tasks",
    "require_task",
    "start_task",
    "task_record",
    "unassign_task",
]


def create_task(
    conn: sqlite3.Connection,
    *,
    kind: str,
    title: str,
    planned_minutes: int,
    priority: str = "normal",
    reference_kind: str = "",
    reference_code: str = "",
    window_start: str = "",
    window_end: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Raise one open task, optionally windowed and referenced."""
    require_labour_schema(conn)
    clean_kind = require_choice(kind, TASK_KINDS, field="task kind")
    clean_title = require_text(title, field="task title")
    planned = require_int_range(
        planned_minutes, field="planned minutes", minimum=1, maximum=MAX_PLANNED_MINUTES
    )
    clean_priority = require_choice(priority, TASK_PRIORITIES, field="priority")
    if not isinstance(reference_kind, str) or not isinstance(reference_code, str):
        raise ValidationError("reference kind and reference code must be text")
    if not isinstance(window_start, str) or not isinstance(window_end, str):
        raise ValidationError("task window start and end must be timestamps")
    clean_ref_kind = reference_kind.strip().lower()
    clean_ref_code = reference_code.strip()
    if bool(clean_ref_kind) != bool(clean_ref_code):
        raise ValidationError("reference kind and reference code must be given together")
    if clean_ref_kind:
        clean_ref_kind = require_choice(clean_ref_kind, REFERENCE_KINDS, field="reference kind")
        clean_ref_code = require_code(clean_ref_code, field="reference code")
    start = normalize_ts(window_start, field="window start") if window_start else ""
    end = normalize_ts(window_end, field="window end") if window_end else ""
    if bool(start) != bool(end):
        raise ValidationError("window start and window end must be given together")
    if start and end <= start:
        raise ValidationError("task window end must be after window start")
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        number = _next_number(conn)
        cursor = conn.execute(
            "INSERT INTO labour_tasks (number, kind, title, reference_kind, "
            "reference_code, planned_minutes, priority, status, window_start, "
            "window_end, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)",
            (
                number,
                clean_kind,
                clean_title,
                clean_ref_kind,
                clean_ref_code,
                planned,
                clean_priority,
                start,
                end,
                clean_note,
                now_ts(),
            ),
        )
        task_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "create",
            task_id,
            {"number": number, "kind": clean_kind, "planned_minutes": planned},
        )
        return task_record(conn, require_task(conn, task_id))


def get_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    require_labour_schema(conn)
    return task_record(conn, require_task(conn, task_id))


def list_tasks(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    worker_code: str | None = None,
    kind: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_labour_schema(conn)
    capped = capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, TASK_STATUSES, field="status"))
    if kind is not None:
        clauses.append("kind = ?")
        params.append(require_choice(kind, TASK_KINDS, field="task kind"))
    worker_filter(conn, clauses, params, worker_code)
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM labour_tasks {where} ORDER BY created_at, id LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [task_record(conn, row) for row in rows]


# Task records, lookup, numbering, and the window-clash guard live
# in labour_tasks_records; re-exported here so existing imports
# keep working. This import precedes the lifecycle import below,
# which reads these names back from this module.
from frostline.labour_tasks_records import (  # noqa: E402,F401,I001
    _next_number,
    _window_clash,
    require_task,
    task_record,
)

# Lifecycle transitions live in labour_task_lifecycle; re-exported here
# so ``labour_tasks.assign_task`` and friends keep working.
from frostline.labour_task_lifecycle import (  # noqa: E402
    assign_task,
    cancel_task,
    complete_task,
    start_task,
    unassign_task,
)
