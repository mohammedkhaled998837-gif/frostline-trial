"""Count-policy reporting: variance analytics and compliance.

Variance analytics judge completed counts in a period against the
policy tolerance: a line is within tolerance when its absolute
variance is at most ``tolerance_bps`` of the expected quantity
(expected zero is within tolerance only when counted zero — finding
stock the system never knew about is never a rounding error).
Accuracy and tolerance rates are exact basis points, floored, and
``None`` when nothing was counted rather than a flattering zero.

Locations are classed as of the period end, so a location that
heated up during the period is judged by the class it ended in.
Shrinkage is the magnitude of negative variances; overage is kept
separate so the two never net each other into looking healthy.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.count_policies import resolve_policy
from frostline.count_policies_schedule import location_rows
from frostline.count_policies_terms import ABC_CLASSES, _as_of, _due_sort_key
from frostline.errors import ValidationError
from frostline.timeutil import format_date
from frostline.validation import capped_limit

__all__ = ["compliance_report", "variance_analytics"]

MAX_PERIOD_DAYS = 3650


def _bp(part: int, whole: int) -> int | None:
    return (part * 10000) // whole if whole > 0 else None


def _empty_bucket() -> dict[str, int]:
    return {
        "counts_completed": 0,
        "lines_counted": 0,
        "exact_lines": 0,
        "within_tolerance_lines": 0,
        "expected_units": 0,
        "counted_units": 0,
        "net_variance_units": 0,
        "gross_variance_units": 0,
        "shrinkage_units": 0,
        "overage_units": 0,
    }


def _finish_bucket(bucket: dict[str, int]) -> dict[str, Any]:
    return {
        **bucket,
        "accuracy_bp": _bp(bucket["exact_lines"], bucket["lines_counted"]),
        "within_tolerance_bp": _bp(bucket["within_tolerance_lines"], bucket["lines_counted"]),
        "shrinkage_bp_of_expected": _bp(bucket["shrinkage_units"], bucket["expected_units"]),
    }


def variance_analytics(
    conn: sqlite3.Connection,
    *,
    period_start: str | date,
    period_end: str | date,
    policy_code: str | None = None,
) -> dict[str, Any]:
    """Accuracy, tolerance, and shrinkage over completed counts."""
    policy = resolve_policy(conn, policy_code)
    if period_start is None or period_end is None:
        raise ValidationError("period start and period end are required")
    start = _as_of(period_start, field="period start")
    end = _as_of(period_end, field="period end")
    if end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    if (end - start).days > MAX_PERIOD_DAYS:
        raise ValidationError(f"period spans more than {MAX_PERIOD_DAYS} days")
    tolerance_bps = int(policy["tolerance_bps"])
    class_by_location = {
        int(item["location_id"]): str(item["abc_class"])
        for item in location_rows(conn, policy, end)
    }
    rows = conn.execute(
        "SELECT counts.id AS count_id, counts.location_id, "
        "substr(counts.completed_at, 1, 7) AS month, "
        "chambers.code AS chamber_code, "
        "count_lines.expected_qty, count_lines.counted_qty "
        "FROM counts "
        "JOIN count_lines ON count_lines.count_id = counts.id "
        "JOIN locations ON locations.id = counts.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "WHERE counts.status = 'completed' "
        "AND count_lines.counted_qty IS NOT NULL "
        "AND substr(counts.completed_at, 1, 10) BETWEEN ? AND ? "
        "ORDER BY counts.completed_at, counts.id",
        (format_date(start), format_date(end)),
    ).fetchall()

    overall = _empty_bucket()
    by_class = {klass: _empty_bucket() for klass in ABC_CLASSES}
    by_chamber: dict[str, dict[str, int]] = {}
    trend: dict[str, dict[str, int]] = {}
    seen_counts: dict[str, set[int]] = {"overall": set()}
    for klass in ABC_CLASSES:
        seen_counts[f"class:{klass}"] = set()

    for row in rows:
        expected = int(row["expected_qty"])
        counted = int(row["counted_qty"])
        variance = counted - expected
        within = (
            counted == 0 if expected == 0 else abs(variance) * 10000 <= tolerance_bps * expected
        )
        klass = class_by_location.get(int(row["location_id"]), "C")
        chamber = str(row["chamber_code"])
        month = str(row["month"])
        buckets = [
            overall,
            by_class[klass],
            by_chamber.setdefault(chamber, _empty_bucket()),
            trend.setdefault(month, _empty_bucket()),
        ]
        for bucket in buckets:
            bucket["lines_counted"] += 1
            bucket["exact_lines"] += 1 if variance == 0 else 0
            bucket["within_tolerance_lines"] += 1 if within else 0
            bucket["expected_units"] += expected
            bucket["counted_units"] += counted
            bucket["net_variance_units"] += variance
            bucket["gross_variance_units"] += abs(variance)
            bucket["shrinkage_units"] += max(0, -variance)
            bucket["overage_units"] += max(0, variance)
        seen_counts["overall"].add(int(row["count_id"]))
        seen_counts[f"class:{klass}"].add(int(row["count_id"]))
        for key, bucket in (
            (f"chamber:{chamber}", by_chamber[chamber]),
            (f"month:{month}", trend[month]),
        ):
            seen = seen_counts.setdefault(key, set())
            if int(row["count_id"]) not in seen:
                seen.add(int(row["count_id"]))
                bucket["counts_completed"] += 1
    overall["counts_completed"] = len(seen_counts["overall"])
    for klass in ABC_CLASSES:
        by_class[klass]["counts_completed"] = len(seen_counts[f"class:{klass}"])

    return {
        "policy_code": policy["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "tolerance_bps": tolerance_bps,
        "overall": _finish_bucket(overall),
        "by_class": [
            {"abc_class": klass, **_finish_bucket(by_class[klass])} for klass in ABC_CLASSES
        ],
        "by_chamber": [
            {"chamber_code": chamber, **_finish_bucket(by_chamber[chamber])}
            for chamber in sorted(by_chamber)
        ],
        "shrinkage_trend": [
            {"month": month, **_finish_bucket(trend[month])} for month in sorted(trend)
        ],
    }


def compliance_report(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """How much of the warehouse is counted on schedule, and what is late."""
    policy = resolve_policy(conn, policy_code)
    capped = capped_limit(limit)
    day = _as_of(as_of)
    locations = location_rows(conn, policy, day)
    due = [item for item in locations if item["is_due"]]
    overdue = [
        item
        for item in locations
        if item["days_overdue"] is not None and int(item["days_overdue"]) > 0
    ]
    due.sort(key=_due_sort_key)
    open_items = conn.execute(
        "SELECT status, COUNT(*) AS n FROM count_schedule_items "
        "WHERE policy_id = ? AND status IN ('scheduled', 'task_created') "
        "GROUP BY status",
        (int(policy["id"]),),
    ).fetchall()
    item_counts = {str(row["status"]): int(row["n"]) for row in open_items}
    total = len(locations)
    return {
        "policy_code": policy["code"],
        "policy_status": policy["status"],
        "as_of": format_date(day),
        "locations": total,
        "due": len(due),
        "overdue": len(overdue),
        "never_counted": sum(1 for item in locations if item["never_counted"]),
        "open_counts": sum(1 for item in locations if item["open_count_id"] is not None),
        "scheduled_items": item_counts.get("scheduled", 0),
        "task_created_items": item_counts.get("task_created", 0),
        "compliance_bp": _bp(total - len(due), total),
        "by_class": [
            {
                "abc_class": klass,
                "locations": sum(1 for item in locations if item["abc_class"] == klass),
                "due": sum(1 for item in due if item["abc_class"] == klass),
                "overdue": sum(1 for item in overdue if item["abc_class"] == klass),
            }
            for klass in ABC_CLASSES
        ],
        "due_locations": due[:capped],
    }
