"""Scheduling reports: coverage requirements against the roster.

A coverage requirement states how many scheduled workers one shift
needs: a weekday (Monday is 0), a shift start minute, and a role —
empty role meaning any worker counts. Requirements are set, not
accumulated: setting the same weekday/start/role again replaces the
headcount, and setting zero (or deactivating) retires the need
without erasing that it was once required.

The coverage report walks a date range and, for every active
requirement matching each date's weekday, counts roster entries
that are ``scheduled`` on that date, start at the requirement's
minute, and carry the requirement's role (any role when the
requirement names none). Entries marked ``leave`` or ``cancelled``
never count: the report's whole point is showing where approved
leave and cancellations opened a hole. Shortfall is what is still
needed; surplus is cover beyond the requirement.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.errors import ValidationError
from frostline.scheduling_schema import require_scheduling_schema
from frostline.validation import require_period

MAX_COVERAGE_DAYS = 92

__all__ = [
    "REQUIREMENT_STATUSES",
    "WEEKDAY_NAMES",
    "coverage_report",
    "list_coverage_requirements",
    "pending_conflicts_report",
    "set_coverage_requirement",
]


def coverage_report(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
    only_shortfalls: bool = False,
) -> dict[str, Any]:
    """Scheduled headcount against requirements, day by day.

    One row per date and matching active requirement. Dates with no
    matching requirement produce no row; the summary counts rows,
    shortfall rows, and total missing headcount across the range.
    """
    require_scheduling_schema(conn)
    if not isinstance(only_shortfalls, bool):
        raise ValidationError(f"only shortfalls must be true or false, got {only_shortfalls!r}")
    start, end = require_period(
        period_start, period_end, max_days=MAX_COVERAGE_DAYS, max_label="coverage"
    )
    requirements = conn.execute(
        "SELECT * FROM scheduling_coverage_requirements WHERE status = 'active' "
        "AND required_headcount > 0 ORDER BY weekday, start_minute, role"
    ).fetchall()
    by_weekday: dict[int, list[sqlite3.Row]] = {}
    for requirement in requirements:
        by_weekday.setdefault(int(requirement["weekday"]), []).append(requirement)
    entries = conn.execute(
        "SELECT work_date, starts_at, role, status FROM scheduling_roster_entries "
        "WHERE work_date BETWEEN ? AND ? AND status = 'scheduled'",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    scheduled: dict[tuple[str, int, str], int] = {}
    scheduled_any_role: dict[tuple[str, int], int] = {}
    for entry in entries:
        start_minute = int(str(entry["starts_at"])[11:13]) * 60 + int(
            str(entry["starts_at"])[14:16]
        )
        key = (str(entry["work_date"]), start_minute, str(entry["role"]).lower())
        scheduled[key] = scheduled.get(key, 0) + 1
        any_key = (str(entry["work_date"]), start_minute)
        scheduled_any_role[any_key] = scheduled_any_role.get(any_key, 0) + 1
    rows: list[dict[str, Any]] = []
    for offset in range((end - start).days + 1):
        current = start + timedelta(days=offset)
        for requirement in by_weekday.get(current.weekday(), []):
            role = str(requirement["role"])
            start_minute = int(requirement["start_minute"])
            if role:
                count = scheduled.get((current.isoformat(), start_minute, role.lower()), 0)
            else:
                count = scheduled_any_role.get((current.isoformat(), start_minute), 0)
            required = int(requirement["required_headcount"])
            shortfall = max(required - count, 0)
            row = {
                "date": current.isoformat(),
                "weekday": current.weekday(),
                "weekday_name": WEEKDAY_NAMES[current.weekday()],
                "role": role,
                "start_minute": start_minute,
                "required_headcount": required,
                "scheduled_headcount": count,
                "shortfall": shortfall,
                "surplus": max(count - required, 0),
            }
            if not only_shortfalls or shortfall > 0:
                rows.append(row)
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "rows": rows,
        "row_count": len(rows),
        "shortfall_rows": sum(1 for row in rows if row["shortfall"] > 0),
        "total_shortfall": sum(int(row["shortfall"]) for row in rows),
        "total_surplus": sum(int(row["surplus"]) for row in rows),
    }


# Coverage requirements live in ``scheduling_coverage_requirements``
# (split for size); re-exported here so callers see one scheduling
# reports module.
from frostline.scheduling_coverage_requirements import (  # noqa: E402
    MAX_HEADCOUNT as MAX_HEADCOUNT,  # noqa: PLC0414
)
from frostline.scheduling_coverage_requirements import (  # noqa: E402
    REQUIREMENT_STATUSES,
    WEEKDAY_NAMES,
    _audit_coverage,  # noqa: F401
    _clean_weekday,  # noqa: F401
    _requirement_record,  # noqa: F401
    list_coverage_requirements,
    set_coverage_requirement,
)

# The pending-conflicts report lives in
# ``scheduling_reports_conflicts`` (split for size); re-exported
# here so callers see one scheduling reports module.
from frostline.scheduling_reports_conflicts import pending_conflicts_report  # noqa: E402
