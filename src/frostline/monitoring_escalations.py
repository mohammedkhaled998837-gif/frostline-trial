"""Excursion escalation aging: what needs escalating right now.

Split from :mod:`frostline.monitoring_excursions`, which keeps the
excursion analytics and re-exports these names so callers see one
excursions module. This module imports nothing from
``monitoring_excursions``, so either module can be imported first.

An unacknowledged excursion escalates past a per-severity age from
the site's own escalation policy, stated by the operator on every
check — there are no built-in ages, because no law or standard sets
them — then again at twice and four times that age, naming the role
to notify at each level. An acknowledged excursion that is *still
out of range* escalates too, one level later: a human has seen it,
but the goods are still warming.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import ValidationError
from frostline.monitoring import Record
from frostline.timeutil import format_ts, minutes_between, parse_ts, utcnow
from frostline.validation import format_temp

_ESCALATION_ROLES = ("shift_lead", "duty_manager", "site_manager")


def _peak_deviation(row: sqlite3.Row) -> int:
    if row["direction"] == "above":
        return int(row["peak_milli"]) - int(row["band_max_milli"])
    return int(row["band_min_milli"]) - int(row["peak_milli"])


def escalations(
    conn: sqlite3.Connection,
    *,
    minor_minutes: int,
    major_minutes: int,
    critical_minutes: int,
    at: str | None = None,
) -> Record:
    """Open excursions past their escalation age, with the role to notify.

    The three ages are the site's escalation policy and must be
    stated by the operator; Frostline invents none of them. Level 1
    (shift lead) at the severity threshold, level 2 (duty manager)
    at twice it, level 3 (site manager) at four times it.
    Acknowledged excursions still out of range enter one level later
    than unacknowledged ones of the same age. Resolved excursions and
    acknowledged excursions back in range never appear. The report
    echoes the policy used, so a page can always be traced to the
    ages the site chose.
    """
    thresholds = {"minor": minor_minutes, "major": major_minutes, "critical": critical_minutes}
    for severity, value in thresholds.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValidationError(f"{severity} escalation threshold must be positive minutes")
    moment = parse_ts(at, field="at") if at else utcnow()
    rows = conn.execute(
        "SELECT e.*, c.code AS chamber_code, s.code AS sensor_code, "
        "c.temp_min_milli AS band_min_milli, c.temp_max_milli AS band_max_milli "
        "FROM excursions e JOIN chambers c ON c.id = e.chamber_id "
        "JOIN sensors s ON s.id = e.sensor_id "
        "WHERE e.status IN ('open', 'acknowledged') AND e.started_at <= ? "
        "ORDER BY e.started_at, e.id",
        (format_ts(moment),),
    ).fetchall()
    items: list[Record] = []
    ungraded_ids: list[int] = []
    for row in rows:
        ongoing = not row["ended_at"]
        if row["status"] == "acknowledged" and not ongoing:
            continue
        if str(row["severity"]) == "ungraded":
            # No operator-stated grading for this chamber, so no
            # per-severity age can judge it; name it separately
            # instead of inventing an age or dropping it silently.
            ungraded_ids.append(int(row["id"]))
            continue
        age = max(0, minutes_between(parse_ts(str(row["started_at"])), moment))
        threshold = thresholds[str(row["severity"])]
        if age < threshold:
            continue
        level = 1
        if age >= 2 * threshold:
            level = 2
        if age >= 4 * threshold:
            level = 3
        if row["status"] == "acknowledged":
            if age < 2 * threshold:
                continue
            level = max(1, level - 1)
        deviation = _peak_deviation(row)
        items.append(
            {
                "excursion_id": int(row["id"]),
                "chamber_code": str(row["chamber_code"]),
                "sensor_code": str(row["sensor_code"]),
                "severity": str(row["severity"]),
                "status": str(row["status"]),
                "ongoing": ongoing,
                "started_at": str(row["started_at"]),
                "age_minutes": age,
                "threshold_minutes": threshold,
                "level": level,
                "notify_role": _ESCALATION_ROLES[level - 1],
                "peak_deviation_milli": deviation,
                "peak_deviation": format_temp(deviation),
                "acknowledged_by": str(row["acknowledged_by"]),
            }
        )
    items.sort(key=lambda item: (-int(item["level"]), -int(item["age_minutes"])))
    by_level = {
        str(level): sum(1 for item in items if item["level"] == level) for level in (1, 2, 3)
    }
    return {
        "at": format_ts(moment),
        "thresholds_minutes": thresholds,
        "total": len(items),
        "by_level": by_level,
        "ungraded_excursion_ids": ungraded_ids,
        "escalations": items,
    }
