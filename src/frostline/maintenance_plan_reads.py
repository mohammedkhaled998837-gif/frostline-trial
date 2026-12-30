"""Preventive plan reads: lookup, listing, and due windows.

Split from :mod:`frostline.maintenance`, which re-exports these
names and owns plan creation and lifecycle transitions. A plan's
due state is always derived against an ``as_of`` reference date so
listings and due windows agree with each other."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError
from frostline.maintenance_equipment import equipment_row
from frostline.maintenance_schema import require_maintenance_schema
from frostline.render import row_to_dict
from frostline.timeutil import add_days, format_date, parse_date, today_utc
from frostline.validation import (
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
)

Connection = sqlite3.Connection
Record = dict[str, Any]

__all__ = [
    "PLAN_STATUSES",
    "due_plans",
    "get_plan",
    "list_plans",
    "plan_dict",
    "plan_row",
]

PLAN_STATUSES = ("active", "paused", "retired")

_PLAN_SELECT = (
    "SELECT p.*, e.code AS equipment_code FROM maintenance_plans p "
    "JOIN maintenance_equipment e ON e.id = p.equipment_id "
)


def plan_dict(row: sqlite3.Row, *, as_of: str | None) -> Record:
    record = row_to_dict(row)
    reference = parse_date(as_of, field="as of") if as_of else today_utc()
    due = parse_date(str(row["next_due_on"]), field="next due on")
    record["days_until_due"] = (due - reference).days
    record["overdue"] = row["status"] == "active" and due < reference
    return record


def plan_row(conn: Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="plan code")
    row = conn.execute(_PLAN_SELECT + "WHERE p.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("maintenance plan", normalized)
    return row  # type: ignore[no-any-return]


def get_plan(conn: Connection, code: str, *, as_of: str | None = None) -> Record:
    require_maintenance_schema(conn)
    return plan_dict(plan_row(conn, code), as_of=as_of)


def list_plans(
    conn: Connection,
    *,
    equipment_code: str | None = None,
    status: str | None = None,
    as_of: str | None = None,
    limit: int = 100,
) -> list[Record]:
    require_maintenance_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if equipment_code is not None:
        clauses.append("p.equipment_id = ?")
        params.append(int(equipment_row(conn, equipment_code)["id"]))
    if status is not None:
        clauses.append("p.status = ?")
        params.append(require_choice(status, PLAN_STATUSES, field="plan status"))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(
        _PLAN_SELECT + where + "ORDER BY p.next_due_on, p.code LIMIT ?",
        [*params, require_positive_int(limit, field="limit")],
    ).fetchall()
    return [plan_dict(row, as_of=as_of) for row in rows]


def due_plans(conn: Connection, *, within_days: int = 30, as_of: str | None = None) -> list[Record]:
    """Active plans due within the window (overdue included), soonest first."""
    require_maintenance_schema(conn)
    window = require_non_negative_int(within_days, field="within days")
    reference = parse_date(as_of, field="as of") if as_of else today_utc()
    rows = conn.execute(
        _PLAN_SELECT + "WHERE p.status = 'active' AND p.next_due_on <= ? "
        "ORDER BY p.next_due_on, p.code",
        (format_date(add_days(reference, window)),),
    ).fetchall()
    return [plan_dict(row, as_of=format_date(reference)) for row in rows]
