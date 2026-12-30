"""Cycle-count programme reporting: what is due and how accurate
completed counts have been.

Split from ``counts`` (the count lifecycle itself); ``counts``
re-exports both functions so existing callers are unchanged.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import add_days, days_between, format_date, parse_date, today_utc
from frostline.validation import require_positive_int


def counts_due(
    conn: sqlite3.Connection,
    *,
    days: int = 90,
    as_of: str | date | None = None,
) -> list[dict[str, Any]]:
    """Active locations not counted within ``days``, oldest first.

    Never-counted locations lead the list: they are the blind spots a
    cycle-count programme exists to eliminate.
    """
    require_positive_int(days, field="days")
    reference = _coerce_date(as_of)
    cutoff = format_date(add_days(reference, -days))
    rows = conn.execute(
        "SELECT locations.code AS location_code, locations.kind AS location_kind, "
        "chambers.code AS chamber_code, "
        "(SELECT MAX(counts.completed_at) FROM counts "
        "WHERE counts.location_id = locations.id AND counts.status = 'completed') "
        "AS last_counted_at, "
        "(SELECT COALESCE(SUM(stock.qty_units), 0) FROM stock "
        "WHERE stock.location_id = locations.id) AS units_stored "
        "FROM locations "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "WHERE locations.status = 'active' "
        "AND (last_counted_at IS NULL OR substr(last_counted_at, 1, 10) <= ?) "
        "ORDER BY last_counted_at IS NOT NULL, last_counted_at, locations.code",
        (cutoff,),
    ).fetchall()
    due: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        last = row["last_counted_at"]
        entry["days_since_count"] = (
            None if not last else days_between(parse_date(str(last)[:10]), reference)
        )
        entry["never_counted"] = not last
        due.append(entry)
    return due


def accuracy_stats(
    conn: sqlite3.Connection,
    *,
    period_start: str | date,
    period_end: str | date,
) -> dict[str, Any]:
    """Inventory accuracy over counts completed in a date period."""
    start = _coerce_date(period_start)
    end = _coerce_date(period_end)
    if end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    row = conn.execute(
        "SELECT COUNT(DISTINCT counts.id) AS counts_completed, "
        "COUNT(count_lines.id) AS lines_counted, "
        "SUM(CASE WHEN count_lines.counted_qty = count_lines.expected_qty "
        "THEN 1 ELSE 0 END) AS exact_lines, "
        "COALESCE(SUM(count_lines.counted_qty - count_lines.expected_qty), 0) "
        "AS net_variance_units, "
        "COALESCE(SUM(ABS(count_lines.counted_qty - count_lines.expected_qty)), 0) "
        "AS gross_variance_units "
        "FROM counts JOIN count_lines ON count_lines.count_id = counts.id "
        "WHERE counts.status = 'completed' AND count_lines.counted_qty IS NOT NULL "
        "AND substr(counts.completed_at, 1, 10) BETWEEN ? AND ?",
        (format_date(start), format_date(end)),
    ).fetchone()
    lines_counted = int(row["lines_counted"])
    exact = int(row["exact_lines"] or 0)
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "counts_completed": int(row["counts_completed"]),
        "lines_counted": lines_counted,
        "exact_lines": exact,
        "variance_lines": lines_counted - exact,
        "net_variance_units": int(row["net_variance_units"]),
        "gross_variance_units": int(row["gross_variance_units"]),
        "exact_match_rate_pct": round(100.0 * exact / lines_counted, 2) if lines_counted else None,
    }


def _coerce_date(value: str | date | None) -> date:
    if value is None:
        return today_utc()
    if isinstance(value, date):
        return value
    return parse_date(value, field="date")
