"""Labour reports: shift cost, task throughput, unassigned aging.

Periods are inclusive calendar dates (``YYYY-MM-DD``), matching the
rest of Frostline's reporting. A shift belongs to the period it
**starts** in, so an overnight shift is costed whole on its start
date rather than split across midnight. A task belongs to the
period it **completed** in.

Costs are exact integer cents from the shift pay model in
``labour`` (rate snapshot, unpaid breaks, overtime beyond standard
minutes, one half-up rounding per shift). Report totals are sums of
per-shift pay, never a re-rounding of aggregated minutes, so the
report always reconciles with the shift list.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.labour import shift_record
from frostline.labour_schema import require_labour_schema
from frostline.money import format_money
from frostline.timeutil import format_date, format_ts, parse_date, parse_ts, utcnow


def _period_bounds(since: str, until: str) -> tuple[str, str]:
    start_day = parse_date(since, field="since")
    end_day = parse_date(until, field="until")
    if end_day < start_day:
        raise ValidationError(f"until {until} is before since {since}")
    return f"{format_date(start_day)}T00:00:00Z", f"{format_date(end_day)}T23:59:59Z"


def labour_cost(conn: sqlite3.Connection, *, since: str, until: str) -> dict[str, Any]:
    """Shift labour cost by worker for shifts starting in the period."""
    require_labour_schema(conn)
    start, end = _period_bounds(since, until)
    rows = conn.execute(
        "SELECT * FROM labour_shifts WHERE starts_at >= ? AND starts_at <= ? "
        "ORDER BY starts_at, id",
        (start, end),
    ).fetchall()
    by_worker: dict[str, dict[str, Any]] = {}
    total_pay = 0
    total_paid = 0
    total_overtime = 0
    for row in rows:
        record = shift_record(conn, row)
        bucket = by_worker.setdefault(
            record["worker_code"],
            {
                "worker_code": record["worker_code"],
                "worker_name": record["worker_name"],
                "shifts": 0,
                "paid_minutes": 0,
                "overtime_minutes": 0,
                "pay_cents": 0,
            },
        )
        bucket["shifts"] += 1
        bucket["paid_minutes"] += record["paid_minutes"]
        bucket["overtime_minutes"] += record["overtime_minutes"]
        bucket["pay_cents"] += record["pay_cents"]
        total_pay += record["pay_cents"]
        total_paid += record["paid_minutes"]
        total_overtime += record["overtime_minutes"]
    workers = [by_worker[code] for code in sorted(by_worker)]
    for bucket in workers:
        bucket["pay"] = format_money(bucket["pay_cents"])
    return {
        "since": since,
        "until": until,
        "shifts": len(rows),
        "paid_minutes": total_paid,
        "overtime_minutes": total_overtime,
        "pay_cents": total_pay,
        "pay": format_money(total_pay),
        "workers": workers,
    }


def task_throughput(conn: sqlite3.Connection, *, since: str, until: str) -> dict[str, Any]:
    """Completed tasks in the period, planned vs actual, by worker/kind."""
    require_labour_schema(conn)
    start, end = _period_bounds(since, until)
    rows = conn.execute(
        "SELECT t.*, w.code AS worker_code FROM labour_tasks t "
        "LEFT JOIN labour_workers w ON w.id = t.worker_id "
        "WHERE t.status = 'done' AND t.completed_at >= ? "
        "AND t.completed_at <= ? ORDER BY t.completed_at, t.id",
        (start, end),
    ).fetchall()

    def summarize(key_of: Any) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = key_of(row)
            bucket = buckets.setdefault(
                key,
                {
                    "key": key,
                    "tasks": 0,
                    "planned_minutes": 0,
                    "actual_minutes": 0,
                },
            )
            bucket["tasks"] += 1
            bucket["planned_minutes"] += int(row["planned_minutes"])
            bucket["actual_minutes"] += int(row["actual_minutes"])
        result = [buckets[key] for key in sorted(buckets)]
        for bucket in result:
            bucket["variance_minutes"] = bucket["actual_minutes"] - bucket["planned_minutes"]
            # Basis points of planned time actually used; 10000 = on plan.
            bucket["actual_vs_planned_bps"] = (
                bucket["actual_minutes"] * 10_000 // bucket["planned_minutes"]
                if bucket["planned_minutes"]
                else 0
            )
        return result

    total_planned = sum(int(row["planned_minutes"]) for row in rows)
    total_actual = sum(int(row["actual_minutes"]) for row in rows)
    return {
        "since": since,
        "until": until,
        "tasks": len(rows),
        "planned_minutes": total_planned,
        "actual_minutes": total_actual,
        "variance_minutes": total_actual - total_planned,
        "by_worker": summarize(lambda row: row["worker_code"] or ""),
        "by_kind": summarize(lambda row: row["kind"]),
    }


def unassigned_aging(conn: sqlite3.Connection, *, as_of: str = "") -> dict[str, Any]:
    """Open unassigned tasks by age bucket, oldest first in detail."""
    require_labour_schema(conn)
    moment = parse_ts(as_of, field="as of") if as_of else utcnow()
    if moment > utcnow() + timedelta(minutes=15):
        raise ValidationError("as of must not be in the future")
    rows = conn.execute(
        "SELECT * FROM labour_tasks WHERE status = 'open' ORDER BY created_at, id"
    ).fetchall()
    buckets = {"under_1_day": 0, "days_1_3": 0, "days_4_7": 0, "over_7_days": 0}
    tasks: list[dict[str, Any]] = []
    for row in rows:
        age_minutes = max(0, int((moment - parse_ts(row["created_at"])).total_seconds()) // 60)
        if age_minutes < 24 * 60:
            buckets["under_1_day"] += 1
        elif age_minutes < 4 * 24 * 60:
            buckets["days_1_3"] += 1
        elif age_minutes < 8 * 24 * 60:
            buckets["days_4_7"] += 1
        else:
            buckets["over_7_days"] += 1
        tasks.append(
            {
                "id": int(row["id"]),
                "number": row["number"],
                "kind": row["kind"],
                "title": row["title"],
                "priority": row["priority"],
                "planned_minutes": int(row["planned_minutes"]),
                "created_at": row["created_at"],
                "age_minutes": age_minutes,
            }
        )
    return {
        "as_of": format_ts(moment),
        "open_tasks": len(rows),
        "buckets": buckets,
        "tasks": tasks,
    }
