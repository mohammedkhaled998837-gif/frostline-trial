"""The due list for report subscriptions (split).

Split from :mod:`frostline.report_subscriptions_runs` for size;
re-exported there so callers keep one import. A run covers whole
dates ending the day before its due date; the covered period
stretches back to where the previous run stopped, so ledger
periods tile with no gaps and no overlaps and one catch-up run
settles every missed period at once.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.db import fetch_all, fetch_one
from frostline.errors import DatabaseError
from frostline.report_subscriptions_common import moment, present_subscription
from frostline.report_subscriptions_schedule import period_for_due
from frostline.report_subscriptions_schema import require_report_subscriptions_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import require_pagination


def last_period_end(conn: sqlite3.Connection, subscription_id: int) -> date | None:
    """The last date any ledgered run covered, if there is one."""
    last = fetch_one(
        conn,
        "SELECT MAX(period_end) AS last_end FROM report_subscription_runs "
        "WHERE subscription_id = ?",
        (subscription_id,),
    )
    if last is None or not last["last_end"]:
        return None
    try:
        return date.fromisoformat(str(last["last_end"]))
    except ValueError:
        raise DatabaseError(
            f"report subscription run ledger holds a corrupt period_end {last['last_end']!r}"
        ) from None


def _covered_period(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[date, date]:
    """The period marking this subscription run now would ledger."""
    due_date = parse_ts(str(row["next_due_at"])).date()
    start, end = period_for_due(
        str(row["cadence"]),
        due_date,
        day_of_month=None if row["day_of_month"] is None else int(row["day_of_month"]),
    )
    last_end = last_period_end(conn, int(row["id"]))
    # Stretch back over missed periods so the ledger tiles -- but
    # not over a pause: periods that passed while paused are
    # skipped, not caught up. A resume since the last run stamps
    # updated_at after last_run_at, which is how the stretch knows
    # the gap was a pause rather than a late mark.
    resumed_since_run = bool(row["last_run_at"]) and parse_ts(str(row["updated_at"])) > parse_ts(
        str(row["last_run_at"])
    )
    if last_end is not None and not resumed_since_run and last_end < date.max:
        start = min(start, last_end + timedelta(days=1))
    return start, end


def due_subscriptions(
    conn: sqlite3.Connection,
    *,
    at: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Active subscriptions whose due moment has arrived, oldest first.

    Each entry carries the period a run marked now would cover,
    stretched back over any missed periods, so the operator script
    knows exactly what to produce before it marks the run.
    """
    require_report_subscriptions_schema(conn)
    require_pagination(limit, 0)
    evaluated = moment(at, field="at")
    rows = fetch_all(
        conn,
        "SELECT * FROM report_subscriptions "
        "WHERE status = 'active' AND next_due_at <= ? "
        "ORDER BY next_due_at, name COLLATE NOCASE LIMIT ?",
        (format_ts(evaluated), limit),
    )
    due: list[dict[str, Any]] = []
    for row in rows:
        entry = present_subscription(row)
        start, end = _covered_period(conn, row)
        entry["period_start"] = start.isoformat()
        entry["period_end"] = end.isoformat()
        entry["overdue"] = str(row["next_due_at"]) < format_ts(evaluated)
        due.append(entry)
    return due
