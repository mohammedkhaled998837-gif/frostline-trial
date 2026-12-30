"""Period and detail reports: compliance, throughput, statements, audit.

These answer questions over a window of time (temperature compliance,
daily throughput). The detail reports for one audience (a customer's
stock statement, the filtered audit trail) live in
:mod:`frostline.reports_periods_detail` (split for size) and are
re-exported here. The snapshot reports — dashboard, occupancy,
valuation — live in :mod:`frostline.reports`, which re-exports
everything here so callers keep one entry point.

Movement quantities are summed by absolute value for throughput: the
ledger's sign convention belongs to inventory, but "units shipped on
Tuesday" is a volume either way. Money stays in integer cents.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.reports_common import _percent
from frostline.timeutil import (
    date_range,
    days_between,
    format_ts,
    minutes_between,
    parse_date,
    parse_ts,
)

MAX_THROUGHPUT_DAYS = 366


def _window_bounds(start: str, end: str) -> tuple[str, str]:
    """Resolve a report window to [start, end) stored timestamps.

    A bare date for ``end`` means "through that whole day", which is
    what an operator typing ``--to 2026-12-26`` expects.
    """
    start_ts = format_ts(parse_ts(start, field="from"))
    end_moment = parse_ts(end, field="to")
    if "T" not in end.strip() and " " not in end.strip():
        end_moment = end_moment + timedelta(days=1)
    end_ts = format_ts(end_moment)
    if end_ts <= start_ts:
        raise ValidationError(f"report window end {end!r} is not after start {start!r}")
    return start_ts, end_ts


def temperature_compliance(
    conn: sqlite3.Connection,
    *,
    start: str,
    end: str,
) -> dict[str, Any]:
    """Per-chamber reading compliance and excursion time in a window.

    Readings are judged against each chamber's current limits; the
    schema does not retain historical limits, so a limit change makes
    older windows approximate. Excursion minutes are the overlap of
    each excursion with the window, capped at the window end for
    excursions still open.
    """
    start_ts, end_ts = _window_bounds(start, end)
    chambers = conn.execute(
        "SELECT id, code, name, kind, temp_min_milli, temp_max_milli FROM chambers ORDER BY code"
    ).fetchall()
    result: list[dict[str, Any]] = []
    for chamber in chambers:
        readings = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN r.temp_milli < ? OR r.temp_milli > ? THEN 1 ELSE 0 END) "
            "AS out_of_range, MIN(r.temp_milli) AS min_milli, "
            "MAX(r.temp_milli) AS max_milli, AVG(r.temp_milli) AS avg_milli "
            "FROM readings r JOIN sensors s ON s.id = r.sensor_id "
            "WHERE s.chamber_id = ? AND r.recorded_at >= ? AND r.recorded_at < ?",
            (
                int(chamber["temp_min_milli"]),
                int(chamber["temp_max_milli"]),
                int(chamber["id"]),
                start_ts,
                end_ts,
            ),
        ).fetchone()
        excursions = conn.execute(
            "SELECT started_at, ended_at FROM excursions "
            "WHERE chamber_id = ? AND started_at < ? "
            "AND (ended_at = '' OR ended_at >= ?)",
            (int(chamber["id"]), end_ts, start_ts),
        ).fetchall()
        window_start = parse_ts(start_ts)
        window_end = parse_ts(end_ts)
        excursion_minutes = 0
        for excursion in excursions:
            began = max(parse_ts(str(excursion["started_at"])), window_start)
            ended_text = str(excursion["ended_at"])
            finished = min(parse_ts(ended_text), window_end) if ended_text else window_end
            if finished > began:
                excursion_minutes += minutes_between(began, finished)
        total = int(readings["total"])
        out = int(readings["out_of_range"] or 0)
        result.append(
            {
                "chamber_code": str(chamber["code"]),
                "chamber_name": str(chamber["name"]),
                "kind": str(chamber["kind"]),
                "readings": total,
                "out_of_range_readings": out,
                "out_of_range_percent": _percent(out, total),
                "compliance_percent": _percent(total - out, total),
                "min_temp_milli": readings["min_milli"],
                "max_temp_milli": readings["max_milli"],
                "avg_temp_milli": (
                    round(float(readings["avg_milli"]), 1)
                    if readings["avg_milli"] is not None
                    else None
                ),
                "excursions": len(excursions),
                "excursion_minutes": excursion_minutes,
            }
        )
    return {"from": start_ts, "to": end_ts, "chambers": result}


def throughput(
    conn: sqlite3.Connection,
    *,
    start: str,
    end: str,
) -> dict[str, Any]:
    """Units received, picked, and shipped per day, inclusive dates."""
    first = parse_date(start, field="from")
    last = parse_date(end, field="to")
    if last < first:
        raise ValidationError(f"throughput end {end!r} is before start {start!r}")
    if days_between(first, last) + 1 > MAX_THROUGHPUT_DAYS:
        raise ValidationError(
            f"throughput window is limited to {MAX_THROUGHPUT_DAYS} days; "
            "split longer ranges into chunks"
        )
    rows = conn.execute(
        "SELECT substr(created_at, 1, 10) AS day, kind, "
        "SUM(ABS(qty_units)) AS units FROM movements "
        "WHERE kind IN ('receive', 'pick', 'ship') "
        "AND substr(created_at, 1, 10) BETWEEN ? AND ? "
        "GROUP BY day, kind",
        (first.isoformat(), last.isoformat()),
    ).fetchall()
    by_day: dict[str, dict[str, int]] = {}
    for row in rows:
        by_day.setdefault(str(row["day"]), {})[str(row["kind"])] = int(row["units"])
    days: list[dict[str, Any]] = []
    totals = {"received": 0, "picked": 0, "shipped": 0}
    for day in date_range(first, last):
        kinds = by_day.get(day.isoformat(), {})
        entry: dict[str, Any] = {
            "date": day.isoformat(),
            "received": kinds.get("receive", 0),
            "picked": kinds.get("pick", 0),
            "shipped": kinds.get("ship", 0),
        }
        totals["received"] += entry["received"]
        totals["picked"] += entry["picked"]
        totals["shipped"] += entry["shipped"]
        days.append(entry)
    span = len(days)
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "days": days,
        "totals": totals,
        "daily_averages": {key: round(value / span, 2) for key, value in totals.items()},
    }


# Detail reports live in reports_periods_detail (split for size),
# which imports _window_bounds from this module; the re-export
# therefore has to come after that definition.
from frostline.reports_periods_detail import audit_entries as audit_entries  # noqa: E402, PLC0414
from frostline.reports_periods_detail import (  # noqa: E402
    customer_statement as customer_statement,  # noqa: PLC0414
)
