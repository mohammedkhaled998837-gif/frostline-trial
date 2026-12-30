"""Operations checks for the health verdict (permits, documents,
risks).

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
from frostline.backup_doctor_ops8 import (
    DOCUMENT_ACK_OUTSTANDING_SQL,
    DOCUMENT_DISPOSITION_DUE_SQL,
    DOCUMENT_REVIEW_OVERDUE_SQL,
    PERMIT_EXPIRED_SQL,
    PERMIT_EXPIRING_SQL,
    RISK_ACTION_OVERDUE_SQL,
    RISK_EXTREME_SQL,
    RISK_REVIEW_OVERDUE_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops8_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Permit, document, and risk red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "permits"):
        now = format_ts(moment)
        expired = _count(conn, PERMIT_EXPIRED_SQL, (now,))
        expiring = _count(conn, PERMIT_EXPIRING_SQL, (now, format_ts(moment + timedelta(hours=24))))
        checks.append(
            _check(
                "permits_alerts",
                "degraded" if expired or expiring else "ok",
                f"{expired} live permit(s) past their window, {expiring} expiring within 24 hours",
                expired_permits=expired,
                expiring_permits=expiring,
            )
        )
    if _table_exists(conn, "documents"):
        reviews = _count(conn, DOCUMENT_REVIEW_OVERDUE_SQL, (today,))
        dispositions = _count(conn, DOCUMENT_DISPOSITION_DUE_SQL, (today,))
        outstanding = _count(conn, DOCUMENT_ACK_OUTSTANDING_SQL)
        checks.append(
            _check(
                "documents_alerts",
                "degraded" if reviews or dispositions or outstanding else "ok",
                f"{reviews} document review(s) overdue, "
                f"{dispositions} disposition(s) due, "
                f"{outstanding} acknowledgement(s) outstanding",
                overdue_reviews=reviews,
                dispositions_due=dispositions,
                outstanding_acknowledgements=outstanding,
            )
        )
    if _table_exists(conn, "risks"):
        reviews = _count(conn, RISK_REVIEW_OVERDUE_SQL, (today,))
        actions = _count(conn, RISK_ACTION_OVERDUE_SQL, (today,))
        extreme = _count(conn, RISK_EXTREME_SQL)
        checks.append(
            _check(
                "risks_alerts",
                "degraded" if reviews or actions or extreme else "ok",
                f"{reviews} risk review(s) overdue, "
                f"{actions} treatment action(s) overdue, "
                f"{extreme} extreme risk(s) open",
                overdue_reviews=reviews,
                overdue_actions=actions,
                extreme_risks=extreme,
            )
        )
    return checks
