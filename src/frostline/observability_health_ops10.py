"""Operations checks for the health verdict (webhooks).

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
from frostline.backup_doctor_ops10 import (
    FAILED_DELIVERY_SQL,
    STALE_PENDING_SQL,
    not_restored_count,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops10_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Webhook red flags."""
    del today  # the webhook windows are timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "webhook_subscriptions"):
        not_restored = not_restored_count(conn)
        failed = _count(conn, FAILED_DELIVERY_SQL)
        stale_before = format_ts(moment - timedelta(days=1))
        stale = _count(conn, STALE_PENDING_SQL, (stale_before, stale_before))
        checks.append(
            _check(
                "webhooks_alerts",
                "degraded" if not_restored or failed or stale else "ok",
                f"{not_restored} webhook subscription(s) restored "
                "without a signing secret to rotate, "
                f"{failed} failed deliveries, "
                f"{stale} pending more than a day past due",
                secret_not_restored=not_restored,
                failed_deliveries=failed,
                stale_pending_deliveries=stale,
            )
        )
    return checks
