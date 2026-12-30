"""Operations findings for ``doctor`` (report subscriptions).

Split out of :mod:`frostline.backup_doctor_ops10` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the schedule or
ledger data itself is inconsistent (a cadence whose parameters
disagree, run periods that overlap, a ``last_run_at`` the ledger
does not hold, a next due moment inside a covered period);
warnings mean operations need attention (active subscriptions
long past due with nobody marking runs, subscriptions paused so
long they were probably forgotten).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
DUE_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM report_subscriptions WHERE status = 'active' AND next_due_at < ?"
)
PAUSED_STALE_SQL = (
    "SELECT COUNT(*) FROM report_subscriptions WHERE status = 'paused' AND updated_at < ?"
)


def ops11_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Report subscription schedule and run-ledger findings."""

    check = _make_check(conn, add)
    if not _table_exists(conn, "report_subscriptions"):
        return
    check(
        "error",
        "report_subscription_incoherent",
        "report subscriptions or runs whose schedule and ledger disagree",
        "SELECT (SELECT COUNT(*) FROM report_subscriptions s WHERE "
        "s.recipients = '' OR length(s.send_time) != 5 "
        "OR s.next_due_at = '' OR s.updated_at < s.created_at "
        "OR s.next_due_at <= s.created_at "
        "OR (s.cadence = 'daily' AND (s.weekday IS NOT NULL "
        "OR s.day_of_month IS NOT NULL)) "
        "OR (s.cadence = 'weekly' AND (s.weekday IS NULL "
        "OR s.day_of_month IS NOT NULL)) "
        "OR (s.cadence = 'monthly' AND (s.weekday IS NOT NULL "
        "OR s.day_of_month IS NULL)) "
        "OR s.last_run_at != COALESCE((SELECT MAX(r.ran_at) "
        "FROM report_subscription_runs r "
        "WHERE r.subscription_id = s.id), '') "
        "OR EXISTS (SELECT 1 FROM report_subscription_runs r "
        "WHERE r.subscription_id = s.id "
        "AND substr(s.next_due_at, 1, 10) <= r.period_end)) "
        "+ (SELECT COUNT(*) FROM report_subscription_runs r WHERE "
        "r.period_end < r.period_start OR r.recipients = '' "
        "OR substr(r.ran_at, 1, 10) <= r.period_end "
        "OR EXISTS (SELECT 1 FROM report_subscription_runs o "
        "WHERE o.subscription_id = r.subscription_id AND o.id != r.id "
        "AND o.period_start <= r.period_end "
        "AND o.period_end >= r.period_start))",
    )
    check(
        "warning",
        "report_subscription_due_overdue",
        "active report subscriptions more than a day past due",
        DUE_OVERDUE_SQL,
        (format_ts(moment - timedelta(days=1)),),
    )
    check(
        "warning",
        "report_subscription_paused_stale",
        "report subscriptions paused for over 90 days",
        PAUSED_STALE_SQL,
        (format_ts(moment - timedelta(days=90)),),
    )
