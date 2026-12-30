"""Incident reports: overdue CAPA actions and period statistics.

Read-only. Overdue means an action is still open or in progress
after its due date; statistics count incidents by when they
*occurred* inside the period, so a late report does not move an
incident into the wrong month.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from frostline.chambers_common import Record
from frostline.incidents_common import CATEGORIES, SEVERITIES, STATUSES
from frostline.incidents_schema import require_incidents_schema
from frostline.render import row_to_dict
from frostline.timeutil import parse_ts, today_utc
from frostline.validation import require_date, require_period, require_text

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def overdue_actions(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    owner: str | None = None,
) -> Record:
    """Open/in-progress actions past due, worst first.

    Ordered by incident severity, then most overdue, so the list an
    operator works from starts with the critical incidents. An
    action due exactly on ``as_of`` is not overdue yet.
    """
    require_incidents_schema(conn)
    day = require_date(as_of, field="as of") if as_of is not None else today_utc()
    clauses = ["a.status IN ('open', 'in_progress')", "a.due_date < ?"]
    params: list[object] = [day.isoformat()]
    if owner is not None:
        clauses.append("a.owner = ?")
        params.append(require_text(owner, field="owner"))
    rows = conn.execute(
        "SELECT a.*, i.number AS incident_number, i.category AS incident_category, "  # noqa: S608
        "i.severity AS incident_severity, i.title AS incident_title, "
        "i.status AS incident_status "
        "FROM incident_actions a JOIN incidents i ON i.id = a.incident_id "
        f"WHERE {' AND '.join(clauses)}",
        params,
    ).fetchall()
    actions = []
    for row in rows:
        record = row_to_dict(row)
        due = date.fromisoformat(str(row["due_date"]))
        record["days_overdue"] = (day - due).days
        actions.append(record)
    actions.sort(
        key=lambda r: (
            _SEVERITY_RANK.get(str(r["incident_severity"]), 9),
            -int(r["days_overdue"]),
            int(r["id"]),
        )
    )
    return {
        "as_of": day.isoformat(),
        "overdue_count": len(actions),
        "actions": actions,
    }


def incident_stats(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
) -> Record:
    """Counts by category/severity/status for incidents in a period.

    The period is inclusive on the occurred date. Every category,
    severity, and status appears (zero when none) so period-over-
    period comparisons line up. ``avg_days_to_close`` covers closed
    incidents only and is ``None`` when none closed; it is whole
    days from occurred to closed, floored.
    """
    require_incidents_schema(conn)
    start, end = require_period(period_start, period_end, max_days=3660, max_label="incident")
    rows = conn.execute(
        "SELECT category, severity, status, occurred_at, closed_at FROM incidents "
        "WHERE substr(occurred_at, 1, 10) BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    by_category = dict.fromkeys(CATEGORIES, 0)
    by_severity = dict.fromkeys(SEVERITIES, 0)
    by_status = dict.fromkeys(STATUSES, 0)
    close_days: list[int] = []
    for row in rows:
        by_category[str(row["category"])] += 1
        by_severity[str(row["severity"])] += 1
        by_status[str(row["status"])] += 1
        if str(row["status"]) == "closed" and str(row["closed_at"]):
            delta = parse_ts(str(row["closed_at"])) - parse_ts(str(row["occurred_at"]))
            close_days.append(max(delta.days, 0))
    open_actions = conn.execute(
        "SELECT COUNT(*) AS n FROM incident_actions a "
        "JOIN incidents i ON i.id = a.incident_id "
        "WHERE a.status IN ('open', 'in_progress') "
        "AND substr(i.occurred_at, 1, 10) BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "total": len(rows),
        "by_category": by_category,
        "by_severity": by_severity,
        "by_status": by_status,
        "closed_count": by_status["closed"],
        "avg_days_to_close": (sum(close_days) // len(close_days) if close_days else None),
        "open_action_count": int(open_actions["n"]) if open_actions else 0,
    }
