"""Operations checks for the health verdict (report subscriptions).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: the check is skipped when its tables
are absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops11 import DUE_OVERDUE_SQL, PAUSED_STALE_SQL
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops11_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Report subscription red flags."""
    del today  # the subscription windows are timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "report_subscriptions"):
        overdue = _count(conn, DUE_OVERDUE_SQL, (format_ts(moment - timedelta(days=1)),))
        paused_stale = _count(conn, PAUSED_STALE_SQL, (format_ts(moment - timedelta(days=90)),))
        checks.append(
            _check(
                "report_subscriptions_alerts",
                "degraded" if overdue or paused_stale else "ok",
                f"{overdue} active report subscription(s) more than "
                f"a day past due, {paused_stale} paused over 90 days",
                due_overdue=overdue,
                paused_stale=paused_stale,
            )
        )
    return checks
