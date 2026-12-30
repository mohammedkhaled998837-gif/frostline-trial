"""Excursion analytics and escalation aging.

Two questions live here:

* **How have excursions behaved?** Duration distribution, time to
  acknowledge, time to return to range, repeat-offender chambers and
  sensors, and when incidents start (hour-of-day and weekday counts,
  in UTC like everything else Frostline stores). One honest limit:
  the schema records ``acknowledged_at`` but no resolution timestamp,
  so "time to resolve" is reported as time to return to range
  (``ended_at - started_at``); the human paperwork time after that is
  in the audit log, not in a column this module can aggregate.
* **What needs escalating right now?** An unacknowledged excursion
  escalates past a per-severity age from the site's escalation
  policy, stated by the operator on every check (no built-in ages),
  then again at twice and four times that age, naming the role to
  notify at each level. An acknowledged excursion that is *still
  out of range* escalates too, one level later: a human has seen
  it, but the goods are still warming.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime

from frostline.chambers import EXCURSION_SEVERITIES
from frostline.monitoring import Record, resolve_window, severity_rank
from frostline.timeutil import format_ts, minutes_between, parse_ts
from frostline.validation import require_code

_DURATION_BUCKETS: tuple[tuple[str, int | None], ...] = (
    ("under_15m", 15),
    ("15m_to_1h", 60),
    ("1h_to_4h", 240),
    ("4h_to_24h", 1440),
    ("over_24h", None),
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(fraction * len(ordered)))
    return ordered[index]


def _stats(values: list[int]) -> Record:
    return {
        "count": len(values),
        "mean_minutes": round(statistics.fmean(values)) if values else None,
        "median_minutes": _percentile(values, 0.5),
        "p90_minutes": _percentile(values, 0.9),
        "max_minutes": max(values) if values else None,
    }


def _excursions_in_window(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None,
    start: datetime,
    end: datetime,
) -> list[sqlite3.Row]:
    clauses = ["e.started_at >= ?", "e.started_at <= ?"]
    params: list[object] = [format_ts(start), format_ts(end)]
    if chamber_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(chamber_code, field="chamber code"))
    return list(
        conn.execute(
            "SELECT e.*, c.code AS chamber_code, s.code AS sensor_code, "  # noqa: S608
            "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli "
            "FROM excursions e JOIN chambers c ON c.id = e.chamber_id "
            "JOIN sensors s ON s.id = e.sensor_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY e.started_at, e.id",
            params,
        )
    )


def _offenders(rows: list[sqlite3.Row], key: str, durations: list[int]) -> list[Record]:
    totals: dict[str, Record] = {}
    for row, duration in zip(rows, durations, strict=True):
        entry = totals.setdefault(
            str(row[key]),
            {
                "code": str(row[key]),
                "excursion_count": 0,
                "total_minutes": 0,
                "worst_severity": "ungraded",
            },
        )
        entry["excursion_count"] += 1
        entry["total_minutes"] += duration
        if severity_rank(str(row["severity"])) > severity_rank(str(entry["worst_severity"])):
            entry["worst_severity"] = str(row["severity"])
    ranked = sorted(
        totals.values(),
        key=lambda item: (-int(item["excursion_count"]), -int(item["total_minutes"]), item["code"]),
    )
    return ranked[:10]


def excursion_analytics(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    at: str | None = None,
) -> Record:
    """Duration, response-time, offender, and timing analytics (default 30d).

    Excursions are selected by start time inside the window. Ongoing
    excursions contribute their age at the window end to durations and
    are counted separately, so a still-open incident is never averaged
    away as if it had finished.
    """
    start, end = resolve_window(since=since, until=until, at=at, default_hours=24 * 30)
    rows = _excursions_in_window(conn, chamber_code=chamber_code, start=start, end=end)
    durations: list[int] = []
    ack_times: list[int] = []
    return_times: list[int] = []
    by_severity = dict.fromkeys(EXCURSION_SEVERITIES, 0)
    buckets = {name: 0 for name, _ in _DURATION_BUCKETS}
    by_hour = dict.fromkeys(range(24), 0)
    by_weekday = dict.fromkeys(_WEEKDAYS, 0)
    ongoing = 0
    for row in rows:
        began = parse_ts(str(row["started_at"]))
        finished = parse_ts(str(row["ended_at"])) if row["ended_at"] else end
        duration = max(0, minutes_between(began, finished))
        durations.append(duration)
        by_severity[str(row["severity"])] += 1
        by_hour[began.hour] += 1
        by_weekday[_WEEKDAYS[began.weekday()]] += 1
        if row["ended_at"]:
            return_times.append(duration)
        else:
            ongoing += 1
        if row["acknowledged_at"]:
            ack_times.append(max(0, minutes_between(began, parse_ts(str(row["acknowledged_at"])))))
        for name, limit in _DURATION_BUCKETS:
            if limit is None or duration < limit:
                buckets[name] += 1
                break
    return {
        "window": {"since": format_ts(start), "until": format_ts(end)},
        "chamber_code": require_code(chamber_code, field="chamber code") if chamber_code else None,
        "total": len(rows),
        "ongoing": ongoing,
        "by_severity": by_severity,
        "duration": _stats(durations),
        "duration_buckets": buckets,
        "time_to_acknowledge": _stats(ack_times),
        "unacknowledged": len(rows) - len(ack_times),
        "time_to_return_to_range": _stats(return_times),
        "repeat_chambers": _offenders(rows, "chamber_code", durations),
        "repeat_sensors": _offenders(rows, "sensor_code", durations),
        "by_hour_utc": {f"{hour:02d}": count for hour, count in by_hour.items()},
        "by_weekday_utc": by_weekday,
        "worst_peak_deviation_milli": max((_peak_deviation(row) for row in rows), default=None),
    }


# Escalation aging lives in ``monitoring_escalations`` (split for
# size); re-exported here so existing imports keep working.
# ``excursion_analytics`` above resolves ``_peak_deviation`` from
# this name at call time.
from frostline.monitoring_escalations import (  # noqa: E402
    _ESCALATION_ROLES,  # noqa: F401
    _peak_deviation,
    escalations,
)

__all__ = ["escalations", "excursion_analytics"]
