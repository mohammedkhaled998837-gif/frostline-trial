"""Labour task lifecycle: start, complete, cancel.

Split from :mod:`frostline.labour_tasks`, which keeps creation and
listing and re-exports these transitions so callers keep one import.
The assign and unassign transitions live in
:mod:`frostline.labour_task_assignment` and are re-exported here.
Every guard is re-judged inside the write transaction from the rows
as they stand, so two dispatchers acting at once cannot both win.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.labour_schema import require_labour_schema
from frostline.labour_tasks import MAX_PLANNED_MINUTES, require_task, task_record
from frostline.timeutil import minutes_between, now_ts, parse_ts, require_not_future
from frostline.validation import require_int_range

__all__ = [
    "assign_task",
    "cancel_task",
    "complete_task",
    "start_task",
    "unassign_task",
]

_audit = audit.entity_recorder("task", "labour.task")


def start_task(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    started_at: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Start an assigned task; one in-progress task per worker."""
    require_labour_schema(conn)
    started = require_not_future(started_at, field="started at") if started_at else now_ts()
    with db_module.transaction(conn):
        task = require_task(conn, task_id)
        if task["status"] != "assigned":
            raise StateError(
                f"task {task['number']} is {task['status']}; only an assigned task can be started"
            )
        worker = conn.execute(
            "SELECT code, status FROM labour_workers WHERE id = ?",
            (int(task["worker_id"]),),
        ).fetchone()
        if worker is not None and worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot start tasks"
            )
        if task["window_start"] and not (task["window_start"] <= started <= task["window_end"]):
            raise ValidationError(
                f"task {task['number']} window is {task['window_start']} to "
                f"{task['window_end']}; it cannot start at {started} outside its window"
            )
        running = conn.execute(
            "SELECT id, number FROM labour_tasks WHERE worker_id = ? "
            "AND status = 'in_progress' AND id <> ? LIMIT 1",
            (int(task["worker_id"]), int(task["id"])),
        ).fetchone()
        if running is not None:
            raise ConflictError(
                f"worker already has task {running['number']} in progress; "
                "complete it before starting another"
            )
        conn.execute(
            "UPDATE labour_tasks SET status = 'in_progress', started_at = ? WHERE id = ?",
            (started, int(task["id"])),
        )
        _audit(
            conn, actor, "start", int(task["id"]), {"number": task["number"], "started_at": started}
        )
        return task_record(conn, require_task(conn, int(task["id"])))


def complete_task(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    actual_minutes: int | None = None,
    completed_at: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Complete an in-progress task, recording actual minutes."""
    require_labour_schema(conn)
    completed = require_not_future(completed_at, field="completed at") if completed_at else now_ts()
    given_actual = (
        require_int_range(
            actual_minutes,
            field="actual minutes",
            minimum=1,
            maximum=MAX_PLANNED_MINUTES,
        )
        if actual_minutes is not None
        else None
    )
    with db_module.transaction(conn):
        task = require_task(conn, task_id)
        if task["status"] != "in_progress":
            raise StateError(
                f"task {task['number']} is {task['status']}; only an "
                "in-progress task can be completed"
            )
        if completed < task["started_at"]:
            raise ValidationError(
                f"completed at {completed} is before the task started at {task['started_at']}"
            )
        actual = given_actual
        if actual is None:
            actual = minutes_between(parse_ts(task["started_at"]), parse_ts(completed))
            if actual <= 0:
                raise ValidationError(
                    "actual minutes cannot be derived from a zero-length "
                    "task; pass actual minutes explicitly"
                )
            if actual > MAX_PLANNED_MINUTES:
                raise ValidationError(
                    f"actual minutes derived from the timestamps ({actual}) exceed "
                    f"the plausible maximum of {MAX_PLANNED_MINUTES}; "
                    "pass actual minutes explicitly"
                )
        conn.execute(
            "UPDATE labour_tasks SET status = 'done', completed_at = ?, "
            "actual_minutes = ? WHERE id = ?",
            (completed, actual, int(task["id"])),
        )
        _audit(
            conn,
            actor,
            "complete",
            int(task["id"]),
            {
                "number": task["number"],
                "planned_minutes": int(task["planned_minutes"]),
                "actual_minutes": actual,
            },
        )
        return task_record(conn, require_task(conn, int(task["id"])))


def cancel_task(
    conn: sqlite3.Connection, task_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Cancel an open or assigned task; work under way must complete."""
    require_labour_schema(conn)
    with db_module.transaction(conn):
        task = require_task(conn, task_id)
        if task["status"] not in ("open", "assigned"):
            raise StateError(f"task {task['number']} is {task['status']} and cannot be cancelled")
        conn.execute(
            "UPDATE labour_tasks SET status = 'cancelled' WHERE id = ?",
            (int(task["id"]),),
        )
        _audit(conn, actor, "cancel", int(task["id"]), {"number": task["number"]})
        return task_record(conn, require_task(conn, int(task["id"])))


# Assignment transitions live in labour_task_assignment (split for
# size); re-exported here so ``labour_task_lifecycle.assign_task``
# and ``unassign_task`` keep working.
from frostline.labour_task_assignment import (  # noqa: E402
    assign_task,
    unassign_task,
)
