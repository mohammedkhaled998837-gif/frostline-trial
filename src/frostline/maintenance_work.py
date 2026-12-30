"""Maintenance execution: work-order transitions, downtime, and reports.

Raising, reading, and listing work orders lives in
``maintenance_work_orders`` and the grouped downtime/cost reports in
``maintenance_work_reports``; both are re-exported here. Transitions track
one job open → in-progress → done/cancelled, with cost in cents and
downtime in minutes, logged against chamber/asset. A work order
whose equipment is linked to a fixed asset under a service hold
cannot start until the hold is released."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.assethold import refuse_if_asset_held
from frostline.errors import StateError, ValidationError
from frostline.maintenance import _audit_work, complete_plan, due_plans, list_calibration_due
from frostline.maintenance_downtime import end_downtime, list_downtime, log_downtime
from frostline.maintenance_schema import require_maintenance_schema
from frostline.timeutil import (
    format_date,
    now_ts,
    parse_date,
    parse_ts,
    require_not_future,
    today_utc,
)
from frostline.validation import optional_text, require_non_negative_int

Connection = sqlite3.Connection
Record = dict[str, Any]

__all__ = [
    "OPEN_WORK_STATUSES",
    "WORK_PRIORITIES",
    "WORK_STATUSES",
    "cancel_work_order",
    "complete_work_order",
    "cost_by_equipment",
    "create_work_order",
    "downtime_by_chamber",
    "end_downtime",
    "get_work_order",
    "list_downtime",
    "list_work_orders",
    "log_downtime",
    "maintenance_summary",
    "start_work_order",
]


def _require_open(row: sqlite3.Row, verb: str) -> None:
    if row["status"] not in OPEN_WORK_STATUSES:
        raise StateError(f"work order {row['number']} is {row['status']}; it cannot be {verb}")


def _refuse_if_linked_asset_held(conn: Connection, row: sqlite3.Row) -> None:
    """Fence work on equipment linked to a held fixed asset.

    The link is the asset register's ``equipment_code`` text. A
    database from before the asset register has no table and
    starts work as before; the hold fence itself likewise
    tolerates a missing hold table.
    """
    equipment_code = row["equipment_code"]
    if equipment_code is None:
        return
    present = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fixed_assets'"
    ).fetchone()
    if present is None:
        return
    linked = conn.execute(
        "SELECT code FROM fixed_assets WHERE equipment_code = ? ORDER BY code",
        (equipment_code,),
    ).fetchall()
    for asset in linked:
        refuse_if_asset_held(conn, str(asset["code"]))


def start_work_order(
    conn: Connection, number: str, *, assignee: str | None = None, actor: str | None = None
) -> Record:
    require_maintenance_schema(conn)
    started = now_ts()
    clean = optional_text(assignee, field="assignee", max_length=100) if assignee else None
    with db_module.transaction(conn):
        row = work_order_row(conn, number)
        if row["status"] != "open":
            raise StateError(
                f"work order {row['number']} is {row['status']}; only open orders start"
            )
        _refuse_if_linked_asset_held(conn, row)
        conn.execute(
            "UPDATE maintenance_work_orders SET status = 'in_progress', started_at = ?, "
            "assignee = COALESCE(?, assignee) WHERE id = ?",
            (started, clean, row["id"]),
        )
        _audit_work(conn, actor, "start", int(row["id"]), {"started_at": started})
    return get_work_order(conn, str(row["number"]))


def complete_work_order(
    conn: Connection,
    number: str,
    *,
    cost_cents: int = 0,
    downtime_minutes: int = 0,
    resolution_note: str = "",
    completed_at: str | None = None,
    complete_plan_too: bool = False,
    actor: str | None = None,
) -> Record:
    """Close a work order; ``complete_plan_too`` also completes its plan."""
    require_maintenance_schema(conn)
    clean_cost = require_non_negative_int(cost_cents, field="cost cents")
    clean_downtime = require_non_negative_int(downtime_minutes, field="downtime minutes")
    completed = require_not_future(completed_at, field="completed at") if completed_at else now_ts()
    with db_module.transaction(conn):
        row = work_order_row(conn, number)
        _require_open(row, "completed")
        # Completion may predate created_at: operators backfill paper
        # records, so only the start/completion order is enforced.
        if row["started_at"] and completed < str(row["started_at"]):
            raise ValidationError("completed at must not be before the start time")
        conn.execute(
            "UPDATE maintenance_work_orders SET status = 'done', completed_at = ?, "
            "completed_by = ?, cost_cents = ?, downtime_minutes = ?, resolution_note = ? "
            "WHERE id = ?",
            (
                completed,
                actor or "operator",
                clean_cost,
                clean_downtime,
                optional_text(resolution_note, field="resolution note", max_length=2000),
                row["id"],
            ),
        )
        detail = {"cost_cents": clean_cost, "downtime_minutes": clean_downtime}
        _audit_work(conn, actor, "complete", int(row["id"]), detail)
        if complete_plan_too and row["plan_id"] is not None:
            complete_plan(
                conn,
                str(row["plan_code"]),
                done_on=format_date(parse_ts(completed).date()),
                actor=actor,
            )
    return get_work_order(conn, str(row["number"]))


def cancel_work_order(
    conn: Connection, number: str, *, reason: str = "", actor: str | None = None
) -> Record:
    require_maintenance_schema(conn)
    with db_module.transaction(conn):
        row = work_order_row(conn, number)
        _require_open(row, "cancelled")
        conn.execute(
            "UPDATE maintenance_work_orders SET status = 'cancelled', "
            "resolution_note = ? WHERE id = ?",
            (optional_text(reason, field="reason", max_length=2000), row["id"]),
        )
        _audit_work(conn, actor, "cancel", int(row["id"]), {})
    return get_work_order(conn, str(row["number"]))


def _counts(conn: Connection, sql: str) -> dict[str, int]:
    return {str(row[0]): int(row[1]) for row in conn.execute(sql).fetchall()}


def maintenance_summary(
    conn: Connection, *, as_of: str | None = None, within_days: int = 30
) -> Record:
    """One-screen state of the plant: assets, plans, work, calibration."""
    require_maintenance_schema(conn)
    reference = parse_date(as_of, field="as of") if as_of else today_utc()
    window = require_non_negative_int(within_days, field="within days")
    plans_due = due_plans(conn, within_days=window, as_of=format_date(reference))
    calibration = list_calibration_due(
        conn, within_days=window, as_of=f"{format_date(reference)}T00:00:00Z"
    )
    orders = list_work_orders(conn, open_only=True, as_of=format_date(reference), limit=1000)
    buckets = {"0-7": 0, "8-30": 0, "31+": 0}
    for order in orders:
        age = int(order["age_days"])
        buckets["0-7" if age <= 7 else "8-30" if age <= 30 else "31+"] += 1
    return {
        "as_of": format_date(reference),
        "within_days": window,
        "plans_overdue": sum(1 for plan in plans_due if plan["overdue"]),
        "plans_due_soon": sum(1 for plan in plans_due if not plan["overdue"]),
        "open_work_total": len(orders),
        "open_work_by_priority": _counts(
            conn,
            "SELECT priority, COUNT(*) FROM maintenance_work_orders "
            "WHERE status IN ('open', 'in_progress') GROUP BY priority",
        ),
        "open_work_age_buckets": buckets,
        "overdue_work_orders": sum(1 for order in orders if order["overdue"]),
        "calibration_overdue": sum(1 for item in calibration if item["overdue"]),
        "calibration_due_soon": sum(1 for item in calibration if not item["overdue"]),
        "open_downtime": _counts(
            conn, "SELECT 'open', COUNT(*) FROM maintenance_downtime WHERE ended_at = ''"
        ).get("open", 0),
    }


# Work-order raising/lookup lives in ``maintenance_work_orders`` and
# the grouped reports in ``maintenance_work_reports`` (split for
# size); re-exported here so callers see one work module.
from frostline.maintenance_work_orders import (  # noqa: E402,F401
    _WORK_SELECT,
    OPEN_WORK_STATUSES,
    WORK_PRIORITIES,
    WORK_STATUSES,
    _next_work_number,
    _work_dict,
    create_work_order,
    get_work_order,
    list_work_orders,
    work_order_row,
)
from frostline.maintenance_work_reports import (  # noqa: E402,F401
    _window,
    cost_by_equipment,
    downtime_by_chamber,
)
