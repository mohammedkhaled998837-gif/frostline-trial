"""Operations checks for the health verdict (api keys, retention).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops12 import (
    EXPIRED_KEY_SQL,
    EXPIRING_KEY_SQL,
    PAUSED_POLICY_STALE_SQL,
    RESTORED_KEY_SQL,
)
from frostline.interchange_import_api_keys import RESTORED_KEY_HASH_PREFIX
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops12_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """API key and retention red flags."""
    del today  # the key and policy windows are timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "api_keys"):
        now = format_ts(moment)
        not_restored = _count(conn, RESTORED_KEY_SQL, (RESTORED_KEY_HASH_PREFIX + "%",))
        expired = _count(conn, EXPIRED_KEY_SQL, (now,))
        expiring = _count(conn, EXPIRING_KEY_SQL, (now, format_ts(moment + timedelta(days=30))))
        checks.append(
            _check(
                "api_keys_alerts",
                "degraded" if not_restored or expired or expiring else "ok",
                f"{not_restored} active api key(s) restored "
                "without a credential to reissue, "
                f"{expired} expired, {expiring} expiring within 30 days",
                credential_not_restored=not_restored,
                expired_keys=expired,
                expiring_keys=expiring,
            )
        )
    if _table_exists(conn, "retention_policies"):
        paused_stale = _count(
            conn, PAUSED_POLICY_STALE_SQL, (format_ts(moment - timedelta(days=90)),)
        )
        checks.append(
            _check(
                "retention_alerts",
                "degraded" if paused_stale else "ok",
                f"{paused_stale} retention policy(ies) paused over 90 days",
                paused_stale=paused_stale,
            )
        )
    return checks
