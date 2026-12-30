"""Labour count tasks raised from schedule items.

Split from :mod:`frostline.count_policies`; ``count_policies``
re-exports :func:`create_count_tasks`. Without labour tables the
programme degrades to a due list: task creation reports
``labour_available: false`` and leaves every item scheduled.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, db
from frostline.count_policies import (
    _close_satisfied_items,
    _policy_row,
    _require_active,
    resolve_policy,
)
from frostline.count_policies_terms import _as_of
from frostline.labour_tasks import create_task
from frostline.timeutil import format_date, now_ts, parse_date
from frostline.validation import capped_limit

__all__ = ["create_count_tasks"]

_audit = audit.entity_recorder("count_policy", "count_schedule")


def _labour_present(conn: sqlite3.Connection) -> bool:
    row = db.fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM sqlite_master WHERE type = 'table' AND name = 'labour_tasks'",
    )
    return row is not None and int(row["n"]) == 1


def _task_priority(item: sqlite3.Row, as_of: date) -> str:
    overdue = parse_date(str(item["due_date"]), field="due date") < as_of
    if overdue and str(item["abc_class"]) == "A":
        return "urgent"
    if overdue or str(item["abc_class"]) == "A":
        return "high"
    if str(item["abc_class"]) == "B":
        return "normal"
    return "low"


def create_count_tasks(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
    limit: int = 100,
    actor: str | None = None,
) -> dict[str, Any]:
    """Raise labour count tasks for scheduled items, oldest due first.

    Without labour tables this reports ``labour_available: false``
    and leaves every item scheduled, so the programme degrades to a
    due list instead of failing.
    """
    policy = resolve_policy(conn, policy_code)
    _require_active(policy, "create count tasks")
    capped = capped_limit(limit)
    day = _as_of(as_of)
    if not _labour_present(conn):
        return {
            "policy_code": policy["code"],
            "as_of": format_date(day),
            "labour_available": False,
            "tasks": [],
            "skipped": [],
            "summary": {"tasks_created": 0, "skipped": 0},
        }
    tasks: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    with db.transaction(conn):
        fresh = _policy_row(conn, str(policy["code"]))
        _require_active(fresh, "create count tasks")
        # A location counted since scheduling needs no task; close its
        # item against that count exactly as generate_schedule does.
        _close_satisfied_items(conn, int(fresh["id"]))
        items = conn.execute(
            "SELECT items.*, locations.code AS location_code, "
            "locations.status AS location_status "
            "FROM count_schedule_items AS items "
            "JOIN locations ON locations.id = items.location_id "
            "WHERE items.policy_id = ? AND items.status = 'scheduled' "
            "ORDER BY items.due_date, locations.code LIMIT ?",
            (int(fresh["id"]), capped),
        ).fetchall()
        for item in items:
            if str(item["location_status"]) != "active":
                skipped.append(
                    {
                        "schedule_item_id": int(item["id"]),
                        "location_code": item["location_code"],
                        "reason": "location_inactive",
                    }
                )
                continue
            task = create_task(
                conn,
                kind="count",
                title=(
                    f"Cycle count {item['location_code']} "
                    f"({item['abc_class']}-class, due {item['due_date']})"
                ),
                planned_minutes=int(fresh["count_minutes"]),
                priority=_task_priority(item, day),
                reference_kind="count",
                reference_code=str(item["location_code"]),
                note=f"count policy {fresh['code']} schedule item {item['id']}",
                actor=actor,
            )
            conn.execute(
                "UPDATE count_schedule_items SET status = 'task_created', "
                "labour_task_id = ?, updated_at = ? "
                "WHERE id = ? AND status = 'scheduled'",
                (int(task["id"]), now_ts(), int(item["id"])),
            )
            tasks.append(
                {
                    "schedule_item_id": int(item["id"]),
                    "location_code": item["location_code"],
                    "abc_class": item["abc_class"],
                    "due_date": item["due_date"],
                    "task_id": int(task["id"]),
                    "task_number": task["number"],
                    "priority": task["priority"],
                    "planned_minutes": int(task["planned_minutes"]),
                }
            )
        _audit(
            conn,
            actor,
            "tasks",
            int(fresh["id"]),
            {"code": fresh["code"], "tasks_created": len(tasks)},
        )
    return {
        "policy_code": policy["code"],
        "as_of": format_date(day),
        "labour_available": True,
        "tasks": tasks,
        "skipped": skipped,
        "summary": {"tasks_created": len(tasks), "skipped": len(skipped)},
    }
