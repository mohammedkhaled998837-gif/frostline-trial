"""Maintenance registry: preventive plans and calibration.

Plans roll forward from the day work was done. Plan reads live in
``maintenance_plan_reads``, the equipment registry in
``maintenance_equipment``, and work orders in ``maintenance_work``;
all are re-exported or reached through here so callers see one
maintenance module."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.maintenance_calibration import list_calibration_due, record_calibration
from frostline.maintenance_schema import require_maintenance_schema
from frostline.timeutil import add_days, format_date, now_ts, parse_date, today_utc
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
    "EQUIPMENT_KINDS",
    "EQUIPMENT_STATUSES",
    "PLAN_STATUSES",
    "complete_plan",
    "create_equipment",
    "create_plan",
    "due_plans",
    "get_equipment",
    "get_plan",
    "list_calibration_due",
    "list_equipment",
    "list_plans",
    "record_calibration",
    "set_equipment_status",
    "set_plan_status",
]

MAX_PLAN_INTERVAL_DAYS = 3650


def create_plan(
    conn: Connection,
    *,
    code: str,
    equipment_code: str,
    title: str,
    interval_days: int,
    checklist: str = "",
    first_due_on: str | None = None,
    last_done_on: str | None = None,
    actor: str | None = None,
) -> Record:
    """Create a plan; ``first_due_on`` wins, else last-done/today + interval."""
    require_maintenance_schema(conn)
    normalized = require_code(code, field="plan code")
    clean_title = require_text(title, field="plan title")
    interval = require_positive_int(interval_days, field="interval days")
    if interval > MAX_PLAN_INTERVAL_DAYS:
        raise ValidationError(f"interval days must be at most {MAX_PLAN_INTERVAL_DAYS}")
    last_done = optional_date(last_done_on, field="last done on")
    if last_done and parse_date(last_done) > today_utc():
        raise ValidationError("last done on must not be in the future")
    if first_due_on is not None and first_due_on.strip():
        next_due = optional_date(first_due_on, field="first due on")
        if last_done and next_due <= last_done:
            raise ValidationError("first due date must be after the last done date")
    else:
        base = parse_date(last_done, field="last done on") if last_done else today_utc()
        next_due = format_date(add_days(base, interval))
    with db_module.transaction(conn):
        equipment = equipment_row(conn, equipment_code)
        if equipment["status"] == "retired":
            raise StateError(f"equipment {equipment['code']} is retired; plans cannot be added")
        existing = conn.execute(
            "SELECT id FROM maintenance_plans WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"plan code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO maintenance_plans (code, equipment_id, title, interval_days, checklist, "
            "status, last_done_on, next_due_on, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                normalized,
                equipment["id"],
                clean_title,
                interval,
                optional_text(checklist, field="checklist", max_length=4000),
                last_done,
                next_due,
                now_ts(),
            ),
        )
        detail = {"code": normalized, "next_due_on": next_due}
        _audit_plan(conn, actor, "create", int(cursor.lastrowid or 0), detail)
    return get_plan(conn, normalized)


def set_plan_status(
    conn: Connection, code: str, *, status: str, actor: str | None = None
) -> Record:
    """Pause, resume, or retire a plan; retired is terminal."""
    require_maintenance_schema(conn)
    new_status = require_choice(status, PLAN_STATUSES, field="plan status")
    with db_module.transaction(conn):
        row = plan_row(conn, code)
        if row["status"] == "retired" and new_status != "retired":
            raise StateError(f"plan {row['code']} is retired and cannot be resumed")
        if new_status == row["status"]:
            return plan_dict(row, as_of=None)
        conn.execute(
            "UPDATE maintenance_plans SET status = ? WHERE id = ?", (new_status, row["id"])
        )
        detail = {"from": str(row["status"]), "to": new_status}
        _audit_plan(conn, actor, "status", int(row["id"]), detail)
    return get_plan(conn, str(row["code"]))


def complete_plan(
    conn: Connection, code: str, *, done_on: str | None = None, actor: str | None = None
) -> Record:
    """Record a plan done and roll its due date; future dates refused."""
    require_maintenance_schema(conn)
    done = parse_date(done_on, field="done on") if done_on else today_utc()
    if done > today_utc():
        raise ValidationError("done on must not be in the future")
    with db_module.transaction(conn):
        row = plan_row(conn, code)
        if row["status"] != "active":
            raise StateError(f"plan {row['code']} is {row['status']}; only active plans complete")
        if row["last_done_on"] and format_date(done) <= str(row["last_done_on"]):
            raise ValidationError("done on must be after the previous completion")
        next_due = format_date(add_days(done, int(row["interval_days"])))
        conn.execute(
            "UPDATE maintenance_plans SET last_done_on = ?, next_due_on = ? WHERE id = ?",
            (format_date(done), next_due, row["id"]),
        )
        detail = {"done_on": format_date(done), "next_due_on": next_due}
        _audit_plan(conn, actor, "complete", int(row["id"]), detail)
    return get_plan(conn, str(row["code"]))


# The equipment registry lives in ``maintenance_equipment`` (split for
# size); re-exported here so existing imports keep working. The plan
# functions above use _audit_plan, equipment_row, and optional_date from it.
from frostline.maintenance_equipment import (  # noqa: E402
    EQUIPMENT_KINDS,
    EQUIPMENT_STATUSES,
    create_equipment,
    get_equipment,
    list_equipment,
    set_equipment_status,
)
from frostline.maintenance_equipment import _audit_downtime as _audit_downtime  # noqa: E402, PLC0414
from frostline.maintenance_equipment import _audit_plan as _audit_plan  # noqa: E402, PLC0414
from frostline.maintenance_equipment import _audit_work as _audit_work  # noqa: E402, PLC0414
from frostline.maintenance_equipment import _linked_id as _linked_id  # noqa: E402, PLC0414
from frostline.maintenance_equipment import chamber_id_for as chamber_id_for  # noqa: E402, PLC0414
from frostline.maintenance_equipment import equipment_dict as equipment_dict  # noqa: E402, PLC0414
from frostline.maintenance_equipment import equipment_row as equipment_row  # noqa: E402, PLC0414
from frostline.maintenance_equipment import optional_date as optional_date  # noqa: E402, PLC0414
from frostline.maintenance_equipment import site_id_for as site_id_for  # noqa: E402, PLC0414

# Plan reads live in ``maintenance_plan_reads`` (split for size);
# re-exported here so existing imports keep working. This bottom
# re-export is load-bearing and must stay after the plan functions
# above: they resolve get_plan, plan_row, plan_dict, and PLAN_STATUSES
# from this module at call time, and siblings read due_plans
# (``maintenance_work``) and plan_row (``maintenance_work_orders``)
# back from here.
from frostline.maintenance_plan_reads import _PLAN_SELECT as _PLAN_SELECT  # noqa: E402, PLC0414
from frostline.maintenance_plan_reads import (  # noqa: E402
    PLAN_STATUSES,
    due_plans,
    get_plan,
    list_plans,
)
from frostline.maintenance_plan_reads import plan_dict as plan_dict  # noqa: E402, PLC0414
from frostline.maintenance_plan_reads import plan_row as plan_row  # noqa: E402, PLC0414
