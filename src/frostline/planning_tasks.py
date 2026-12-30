"""Planning: the labour task queue, scored from live warehouse state.

Read-only, like the rest of planning: the queue is derived from
current state and returned with its scoring stated openly, never
applied. Split out of :mod:`frostline.planning_schedule`, which
re-exports :func:`task_queue` and :data:`TASK_TYPES` so existing
callers keep one entry point.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.timeutil import format_date, format_ts, parse_ts, utcnow
from frostline.validation import require_int_range, require_positive_int

__all__ = ["TASK_TYPES", "task_queue"]

# The task types whose hands-on minutes the operator must state.
# Durations are site planning policy, not measurements Frostline can
# assume, so there is no built-in minutes table to fall back on.
TASK_TYPES: tuple[str, ...] = (
    "excursion",
    "receipt",
    "order_pick",
    "order_ship",
    "count",
    "expiry_sweep",
    "near_expiry",
    "invoice_overdue",
)


def _validated_minutes(minutes: dict[str, int]) -> dict[str, int]:
    """The operator's minutes for every task type, judged complete."""
    missing = [kind for kind in TASK_TYPES if kind not in minutes]
    if missing:
        raise ValidationError(
            "minutes is required for every task type; missing: "
            + ", ".join(missing)
            + " (operator/site planning policy; no default)"
        )
    unknown = sorted(set(minutes) - set(TASK_TYPES))
    if unknown:
        raise ValidationError(f"unknown task type in minutes: {', '.join(unknown)}")
    for kind in TASK_TYPES:
        require_positive_int(minutes[kind], field=f"{kind} minutes")
    return dict(minutes)


def _age_hours(stamp: str, now: datetime) -> float:
    if not stamp:
        return 0.0
    return max(0.0, (now - parse_ts(stamp)).total_seconds() / 3600)


def task_queue(
    conn: sqlite3.Connection,
    *,
    count_due_days: int,
    expiry_within_days: int,
    minutes: dict[str, int],
    as_of: str | datetime | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Today's labour queue, derived from live state and scored openly.

    Base scores (higher = sooner): unacknowledged excursion 100
    (+30 critical / +15 major, +1 per hour open up to +20), expired
    stock awaiting sweep 90, arrived receipt 80, packed order to ship
    75, expected receipt due today or overdue 70, order to pick 60
    (+2 per priority point up to +20, +15 when the ship time has
    passed), near-expiry lots 50, overdue invoice 45 (+1 per week
    overdue up to +10), cycle count due 40.

    ``count_due_days``, ``expiry_within_days``, and the estimated
    hands-on ``minutes`` for every type in :data:`TASK_TYPES` are
    operator/site planning policy: the caller states all of them
    explicitly, because no duration or window is built in. Minutes
    are scaled by line count for receipts and orders.
    """
    require_positive_int(count_due_days, field="count due days")
    require_int_range(expiry_within_days, field="expiry within days", minimum=0, maximum=365)
    require_positive_int(limit, field="limit")
    estimates = _validated_minutes(minutes)
    if as_of is None:
        now = utcnow()
    elif isinstance(as_of, datetime):
        now = as_of
    else:
        now = parse_ts(as_of, field="as of")
    today = now.date()
    today_text = format_date(today)
    tasks: list[dict[str, Any]] = []

    def add(kind: str, reference: str, score: float, detail: str, est: int) -> None:
        tasks.append(
            {
                "type": kind,
                "reference": reference,
                "priority_score": round(score, 1),
                "estimated_minutes": est,
                "detail": detail,
            }
        )

    for row in conn.execute(
        "SELECT excursions.id, excursions.severity, excursions.started_at, "
        "chambers.code AS chamber_code FROM excursions "
        "JOIN chambers ON chambers.id = excursions.chamber_id "
        "WHERE excursions.status = 'open'"
    ):
        bonus = {"critical": 30, "major": 15, "minor": 0}[str(row["severity"])]
        age = min(20.0, _age_hours(str(row["started_at"]), now))
        add(
            "excursion",
            f"excursion:{row['id']}",
            _BASE_SCORE["excursion"] + bonus + age,
            f"{row['severity']} excursion in {row['chamber_code']} awaiting acknowledgement",
            estimates["excursion"],
        )

    expired = conn.execute(
        "SELECT COUNT(DISTINCT lots.id) AS lots, COALESCE(SUM(stock.qty_units), 0) AS units "
        "FROM lots JOIN stock ON stock.lot_id = lots.id "
        "WHERE lots.status = 'available' AND lots.expiry_date != '' AND lots.expiry_date < ? "
        "AND stock.qty_units > 0",
        (today_text,),
    ).fetchone()
    if int(expired["lots"]) > 0:
        add(
            "expiry_sweep",
            "expiry-sweep",
            _BASE_SCORE["expiry_sweep"],
            f"{expired['lots']} expired lots holding {expired['units']} units need quarantine",
            estimates["expiry_sweep"],
        )
    near = conn.execute(
        "SELECT COUNT(DISTINCT lots.id) AS lots, COALESCE(SUM(stock.qty_units), 0) AS units "
        "FROM lots JOIN stock ON stock.lot_id = lots.id "
        "WHERE lots.status = 'available' AND lots.expiry_date BETWEEN ? AND ? "
        "AND stock.qty_units > 0",
        (today_text, format_date(today + timedelta(days=expiry_within_days))),
    ).fetchone()
    if int(near["lots"]) > 0:
        add(
            "near_expiry",
            "near-expiry",
            _BASE_SCORE["near_expiry"],
            f"{near['lots']} lots ({near['units']} units) expire within "
            f"{expiry_within_days} days; push FEFO picking or markdown",
            estimates["near_expiry"],
        )

    for row in conn.execute(
        "SELECT receipts.reference, receipts.status, receipts.expected_at, "
        "customers.code AS customer_code, COUNT(receipt_lines.id) AS line_count "
        "FROM receipts JOIN customers ON customers.id = receipts.customer_id "
        "LEFT JOIN receipt_lines ON receipt_lines.receipt_id = receipts.id "
        "WHERE receipts.status IN ('expected', 'arrived', 'receiving') "
        "GROUP BY receipts.id"
    ):
        arrived = row["status"] in ("arrived", "receiving")
        due = bool(row["expected_at"]) and str(row["expected_at"])[:10] <= today_text
        if not arrived and not due:
            continue
        kind = "receipt"
        score = _BASE_SCORE["receipt_arrived" if arrived else "receipt_expected"]
        add(
            kind,
            str(row["reference"]),
            score,
            f"{'unload' if arrived else 'expected'} receipt for {row['customer_code']} "
            f"({row['line_count']} lines)",
            estimates["receipt"] + 5 * int(row["line_count"]),
        )

    for row in conn.execute(
        "SELECT orders.reference, orders.status, orders.requested_ship_at, "
        "orders.priority, customers.code AS customer_code, "
        "COUNT(order_lines.id) AS line_count "
        "FROM orders JOIN customers ON customers.id = orders.customer_id "
        "LEFT JOIN order_lines ON order_lines.order_id = orders.id "
        "WHERE orders.status IN ('confirmed', 'picking', 'packed') "
        "GROUP BY orders.id"
    ):
        if row["status"] == "packed":
            add(
                "order_ship",
                str(row["reference"]),
                _BASE_SCORE["order_ship"],
                f"packed order for {row['customer_code']} awaiting carrier",
                estimates["order_ship"],
            )
            continue
        score = _BASE_SCORE["order_pick"] + min(20, 2 * max(0, int(row["priority"])))
        overdue = bool(row["requested_ship_at"]) and str(row["requested_ship_at"]) < format_ts(now)
        if overdue:
            score += 15
        add(
            "order_pick",
            str(row["reference"]),
            score,
            f"pick order for {row['customer_code']} ({row['line_count']} lines)"
            + ("; ship time passed" if overdue else ""),
            estimates["order_pick"] + 5 * int(row["line_count"]),
        )

    tasks.extend(_invoice_tasks(conn, today=today, estimates=estimates))
    tasks.extend(
        _count_tasks(conn, today=today, count_due_days=count_due_days, estimates=estimates)
    )

    tasks.sort(key=lambda item: (-item["priority_score"], item["type"], item["reference"]))
    tasks = tasks[:limit]
    by_type: dict[str, dict[str, int]] = {}
    for task in tasks:
        bucket = by_type.setdefault(task["type"], {"tasks": 0, "estimated_minutes": 0})
        bucket["tasks"] += 1
        bucket["estimated_minutes"] += int(task["estimated_minutes"])
    return {
        "as_of": format_ts(now),
        "tasks": tasks,
        "summary": {
            "tasks": len(tasks),
            "estimated_minutes": sum(int(task["estimated_minutes"]) for task in tasks),
            "by_type": by_type,
        },
    }


# Invoice and cycle-count sources live in planning_tasks_sources,
# with the shared base-score table; re-exported here so existing
# imports keep working.
from frostline.planning_tasks_sources import (  # noqa: E402,F401
    _BASE_SCORE,
    _count_tasks,
    _invoice_tasks,
    _task,
)
