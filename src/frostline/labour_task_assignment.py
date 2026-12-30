"""Labour task assignment: assign and unassign transitions.

Split from :mod:`frostline.labour_task_lifecycle`, which keeps the
start, complete, and cancel transitions and re-exports these so
callers keep one import. Every guard is re-judged inside the write
transaction from the rows as they stand, so two dispatchers
assigning at once cannot both win.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.labour import require_worker
from frostline.labour_schema import require_labour_schema
from frostline.labour_tasks_records import _window_clash, require_task, task_record
from frostline.validation import require_positive_int

__all__ = [
    "assign_task",
    "unassign_task",
]

_audit = audit.entity_recorder("task", "labour.task")


def assign_task(
    conn: sqlite3.Connection,
    task_id: int,
    worker_code: str,
    *,
    shift_id: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Assign (or reassign) an open/assigned task to an active worker."""
    require_labour_schema(conn)
    clean_shift = require_positive_int(shift_id, field="shift id") if shift_id is not None else None
    with db_module.transaction(conn):
        task = require_task(conn, task_id)
        if task["status"] not in ("open", "assigned"):
            raise StateError(f"task {task['number']} is {task['status']} and cannot be assigned")
        worker = require_worker(conn, worker_code)
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot be assigned tasks"
            )
        if clean_shift is not None:
            shift = conn.execute(
                "SELECT * FROM labour_shifts WHERE id = ?", (clean_shift,)
            ).fetchone()
            if shift is None:
                raise NotFoundError("shift", clean_shift)
            if int(shift["worker_id"]) != int(worker["id"]):
                raise ValidationError(
                    f"shift {clean_shift} does not belong to worker {worker['code']}"
                )
            if task["window_start"] and not (
                shift["starts_at"] <= task["window_start"]
                and shift["ends_at"] >= task["window_end"]
            ):
                raise ConflictError(
                    f"shift {clean_shift} ({shift['starts_at']} to "
                    f"{shift['ends_at']}) does not cover the task window "
                    f"({task['window_start']} to {task['window_end']})"
                )
        clash = _window_clash(
            conn,
            worker_id=int(worker["id"]),
            task_id=int(task["id"]),
            window_start=task["window_start"],
            window_end=task["window_end"],
        )
        if clash is not None:
            raise ConflictError(
                f"worker {worker['code']} already has task {clash['number']} "
                f"windowed {clash['window_start']} to {clash['window_end']} "
                "overlapping this task"
            )
        conn.execute(
            "UPDATE labour_tasks SET status = 'assigned', worker_id = ?, shift_id = ? WHERE id = ?",
            (int(worker["id"]), clean_shift, int(task["id"])),
        )
        _audit(
            conn,
            actor,
            "assign",
            int(task["id"]),
            {"number": task["number"], "worker_code": worker["code"], "shift_id": clean_shift},
        )
        return task_record(conn, require_task(conn, int(task["id"])))


def unassign_task(
    conn: sqlite3.Connection, task_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Return an assigned task to the open pool."""
    require_labour_schema(conn)
    with db_module.transaction(conn):
        task = require_task(conn, task_id)
        if task["status"] != "assigned":
            raise StateError(
                f"task {task['number']} is {task['status']}; only an assigned "
                "task can be unassigned"
            )
        conn.execute(
            "UPDATE labour_tasks SET status = 'open', worker_id = NULL, "
            "shift_id = NULL WHERE id = ?",
            (int(task["id"]),),
        )
        _audit(conn, actor, "unassign", int(task["id"]), {"number": task["number"]})
        return task_record(conn, require_task(conn, int(task["id"])))
