"""Operations checks for the health verdict (portal tokens).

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
from frostline.backup_doctor_ops9 import (
    EXPIRED_ACCESS_SQL,
    EXPIRING_ACCESS_SQL,
    RESTORED_CREDENTIAL_SQL,
)
from frostline.interchange_import_portal_tokens import RESTORED_HASH_PREFIX
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops9_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Portal token red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "portal_tokens"):
        now = format_ts(moment)
        not_restored = _count(conn, RESTORED_CREDENTIAL_SQL, (RESTORED_HASH_PREFIX + "%",))
        expired = _count(conn, EXPIRED_ACCESS_SQL, (now,))
        expiring = _count(conn, EXPIRING_ACCESS_SQL, (now, format_ts(moment + timedelta(days=30))))
        checks.append(
            _check(
                "portal_tokens_alerts",
                "degraded" if not_restored or expired or expiring else "ok",
                f"{not_restored} active portal token(s) restored "
                "without a credential to reissue, "
                f"{expired} expired, {expiring} expiring within 30 days",
                credential_not_restored=not_restored,
                expired_tokens=expired,
                expiring_tokens=expiring,
            )
        )
    return checks
