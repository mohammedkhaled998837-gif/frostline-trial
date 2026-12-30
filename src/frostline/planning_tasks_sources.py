"""Invoice and cycle-count sources for the labour task queue.

Split from :mod:`frostline.planning_tasks` at the source seam,
with the shared base-score table both halves score from; the
names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.planning import _as_of_date
from frostline.timeutil import format_date

# Base priority scores. Higher is sooner. Age/urgency bonuses are
# added on top and capped, so an ancient low task never outranks a
# fresh food-safety excursion. See task_queue for the full table.
_BASE_SCORE = {
    "excursion": 100,
    "expiry_sweep": 90,
    "receipt_arrived": 80,
    "order_ship": 75,
    "receipt_expected": 70,
    "order_pick": 60,
    "near_expiry": 50,
    "invoice_overdue": 45,
    "count": 40,
}


def _task(kind: str, reference: str, score: float, detail: str, est: int) -> dict[str, Any]:
    return {
        "type": kind,
        "reference": reference,
        "priority_score": round(score, 1),
        "estimated_minutes": est,
        "detail": detail,
    }


def _invoice_tasks(
    conn: sqlite3.Connection, *, today: date, estimates: dict[str, int]
) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT invoices.number, invoices.due_at, invoices.total_cents, "
        "invoices.paid_cents, customers.code AS customer_code "
        "FROM invoices JOIN customers ON customers.id = invoices.customer_id "
        "WHERE invoices.status = 'overdue' "
        "OR (invoices.status = 'issued' AND invoices.due_at != '' AND invoices.due_at < ?)",
        (format_date(today),),
    ):
        weeks = 0.0
        if row["due_at"]:
            weeks = max(0.0, (today - _as_of_date(str(row["due_at"])[:10])).days / 7)
        tasks.append(
            _task(
                "invoice_overdue",
                str(row["number"]),
                _BASE_SCORE["invoice_overdue"] + min(10.0, weeks),
                f"overdue invoice for {row['customer_code']}, balance "
                f"{int(row['total_cents']) - int(row['paid_cents'])} cents",
                estimates["invoice_overdue"],
            )
        )
    return tasks


def _count_tasks(
    conn: sqlite3.Connection,
    *,
    today: date,
    count_due_days: int,
    estimates: dict[str, int],
) -> list[dict[str, Any]]:
    cutoff = format_date(today - timedelta(days=count_due_days))
    return [
        _task(
            "count",
            str(row["code"]),
            _BASE_SCORE["count"],
            f"cycle count due ({row['units']} units, last counted "
            f"{str(row['last_counted'])[:10] if row['last_counted'] else 'never'})",
            estimates["count"],
        )
        for row in conn.execute(
            "SELECT locations.code, MAX(counts.completed_at) AS last_counted, "
            "COALESCE(SUM(stock.qty_units), 0) AS units "
            "FROM locations "
            "LEFT JOIN counts ON counts.location_id = locations.id "
            "AND counts.status = 'completed' "
            "LEFT JOIN stock ON stock.location_id = locations.id "
            "WHERE locations.status = 'active' "
            "AND NOT EXISTS (SELECT 1 FROM counts AS open_counts "
            "WHERE open_counts.location_id = locations.id AND open_counts.status = 'open') "
            "GROUP BY locations.id "
            "HAVING units > 0 AND (last_counted IS NULL OR substr(last_counted, 1, 10) <= ?)",
            (cutoff,),
        )
    ]
