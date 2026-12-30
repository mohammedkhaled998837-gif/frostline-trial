"""Operations checks for the health verdict (scheduling,
assets, service desk).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the overdue definitions are shared with
``doctor`` so the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops6 import (
    ASSET_PAST_LIFE_SQL,
    SCHEDULING_LEAVE_PENDING_SQL,
    SERVICEDESK_SLA_BREACH_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops6_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Scheduling, asset, and service-desk red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "scheduling_patterns"):
        pending = _count(conn, SCHEDULING_LEAVE_PENDING_SQL, (today,))
        swaps = _count(
            conn,
            "SELECT COUNT(*) FROM scheduling_swap_requests "
            "WHERE status = 'pending' AND created_at < ?",
            (format_ts(moment - timedelta(days=14)),),
        )
        checks.append(
            _check(
                "scheduling_alerts",
                "degraded" if pending or swaps else "ok",
                f"{pending} leave request(s) pending past start, "
                f"{swaps} swap(s) pending over a fortnight",
                pending_leave=pending,
                stale_swaps=swaps,
            )
        )
    if _table_exists(conn, "fixed_assets"):
        past_life = _count(conn, ASSET_PAST_LIFE_SQL, (today,))
        checks.append(
            _check(
                "assets_alerts",
                "degraded" if past_life else "ok",
                f"{past_life} active asset(s) past useful life",
                past_useful_life=past_life,
            )
        )
    if _table_exists(conn, "service_tickets"):
        now = format_ts(moment)
        breaches = _count(conn, SERVICEDESK_SLA_BREACH_SQL, (now, now))
        waiting = _count(
            conn,
            "SELECT COUNT(*) FROM service_tickets WHERE status = 'waiting' AND updated_at < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        checks.append(
            _check(
                "servicedesk_alerts",
                "degraded" if breaches or waiting else "ok",
                f"{breaches} ticket(s) breaching SLA, {waiting} waiting over a week",
                sla_breaches=breaches,
                stale_waiting=waiting,
            )
        )
    return checks
