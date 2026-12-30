"""Work orders: raising, reading, and listing maintenance jobs.

Split from :mod:`frostline.maintenance_work`, which re-exports these
names and owns the lifecycle transitions and reports. A work order
tracks one job open → in-progress → done/cancelled, logged against
chamber/asset."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.maintenance import (
    _audit_work,
    chamber_id_for,
    equipment_row,
    optional_date,
    plan_row,
)
from frostline.maintenance_schema import require_maintenance_schema
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, parse_date, parse_ts, today_utc
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
    require_text,
)

Connection = sqlite3.Connection
Record = dict[str, Any]

__all__ = [
    "OPEN_WORK_STATUSES",
    "WORK_PRIORITIES",
    "WORK_STATUSES",
    "create_work_order",
    "get_work_order",
    "list_work_orders",
    "work_order_row",
]

WORK_PRIORITIES = ("low", "normal", "high", "urgent")
WORK_STATUSES = ("open", "in_progress", "done", "cancelled")
OPEN_WORK_STATUSES = ("open", "in_progress")

_WORK_SELECT = (
    "SELECT w.*, e.code AS equipment_code, p.code AS plan_code, c.code AS chamber_code "
    "FROM maintenance_work_orders w LEFT JOIN maintenance_equipment e ON e.id = w.equipment_id "
    "LEFT JOIN maintenance_plans p ON p.id = w.plan_id LEFT JOIN chambers c ON c.id = w.chamber_id "
)


def _work_dict(row: sqlite3.Row, *, as_of: str | None = None) -> Record:
    record = row_to_dict(row)
    reference = parse_date(as_of, field="as of") if as_of else today_utc()
    record["age_days"] = max(0, (reference - parse_ts(str(row["created_at"])).date()).days)
    record["overdue"] = bool(
        row["status"] in OPEN_WORK_STATUSES
        and row["scheduled_for"]
        and str(row["scheduled_for"]) < format_date(reference)
    )
    return record


def work_order_row(conn: Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="work order number")
    row = conn.execute(_WORK_SELECT + "WHERE w.number = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("work order", normalized)
    return row  # type: ignore[no-any-return]


def _next_work_number(conn: Connection) -> str:
    """Next ``WO-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="WO", table="maintenance_work_orders")


def create_work_order(
    conn: Connection,
    *,
    title: str,
    equipment_code: str | None = None,
    plan_code: str | None = None,
    chamber_code: str | None = None,
    description: str = "",
    priority: str = "normal",
    assignee: str = "",
    scheduled_for: str | None = None,
    actor: str | None = None,
) -> Record:
    """Raise a work order; a plan pins the equipment, chamber is inherited."""
    require_maintenance_schema(conn)
    clean_title = require_text(title, field="work order title")
    clean_priority = require_choice(priority, WORK_PRIORITIES, field="priority")
    scheduled = optional_date(scheduled_for, field="scheduled for")
    with db_module.transaction(conn):
        equipment = equipment_row(conn, equipment_code) if equipment_code else None
        plan = plan_row(conn, plan_code) if plan_code else None
        if plan is not None:
            if plan["status"] == "retired":
                raise StateError(f"plan {plan['code']} is retired; work orders cannot be raised")
            if equipment is not None and int(equipment["id"]) != int(plan["equipment_id"]):
                raise ValidationError(
                    f"plan {plan['code']} belongs to equipment "
                    f"{plan['equipment_code']}, not {equipment['code']}"
                )
            equipment = equipment_row(conn, str(plan["equipment_code"]))
        if equipment is not None and equipment["status"] == "retired":
            raise StateError(
                f"equipment {equipment['code']} is retired; work orders cannot be raised"
            )
        chamber_id = chamber_id_for(conn, chamber_code)
        if chamber_id is None and equipment is not None and equipment["chamber_id"] is not None:
            chamber_id = int(equipment["chamber_id"])
            chamber = conn.execute(
                "SELECT code, status FROM chambers WHERE id = ?", (chamber_id,)
            ).fetchone()
            if chamber is not None and chamber["status"] == "decommissioned":
                raise StateError(f"chamber {chamber['code']} is decommissioned")
        number = _next_work_number(conn)
        cursor = conn.execute(
            "INSERT INTO maintenance_work_orders (number, equipment_id, plan_id, chamber_id, "
            "title, description, priority, status, assignee, scheduled_for, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
            (
                number,
                int(equipment["id"]) if equipment is not None else None,
                int(plan["id"]) if plan is not None else None,
                chamber_id,
                clean_title,
                optional_text(description, field="description", max_length=2000),
                clean_priority,
                optional_text(assignee, field="assignee", max_length=100),
                scheduled,
                now_ts(),
            ),
        )
        detail = {"number": number, "priority": clean_priority}
        _audit_work(conn, actor, "create", int(cursor.lastrowid or 0), detail)
    return get_work_order(conn, number)


def get_work_order(conn: Connection, number: str, *, as_of: str | None = None) -> Record:
    require_maintenance_schema(conn)
    return _work_dict(work_order_row(conn, number), as_of=as_of)


def list_work_orders(
    conn: Connection,
    *,
    status: str | None = None,
    equipment_code: str | None = None,
    open_only: bool = False,
    as_of: str | None = None,
    limit: int = 100,
) -> list[Record]:
    require_maintenance_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if open_only:
        clauses.append("w.status IN ('open', 'in_progress')")
    elif status is not None:
        clauses.append("w.status = ?")
        params.append(require_choice(status, WORK_STATUSES, field="work order status"))
    if equipment_code is not None:
        clauses.append("w.equipment_id = ?")
        params.append(int(equipment_row(conn, equipment_code)["id"]))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(
        _WORK_SELECT + where + "ORDER BY CASE w.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
        "WHEN 'normal' THEN 2 ELSE 3 END, w.created_at, w.number LIMIT ?",
        [*params, require_positive_int(limit, field="limit")],
    ).fetchall()
    return [_work_dict(row, as_of=as_of) for row in rows]
