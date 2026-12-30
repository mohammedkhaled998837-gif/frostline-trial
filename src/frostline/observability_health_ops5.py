"""Operations checks for the health verdict (incidents,
onboarding, transport).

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
from frostline.backup_doctor_ops5 import (
    INCIDENT_ACTION_OVERDUE_SQL,
    ONBOARDING_DOCUMENT_EXPIRY_SQL,
    TRANSPORT_ROUTE_STALE_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops5_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Incident, onboarding, and transport red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "incidents"):
        overdue = _count(conn, INCIDENT_ACTION_OVERDUE_SQL, (today,))
        stale = _count(
            conn,
            "SELECT COUNT(*) FROM incidents "
            "WHERE status IN ('open', 'investigating') "
            "AND reported_at < ?",
            (format_ts(moment - timedelta(days=30)),),
        )
        checks.append(
            _check(
                "incidents_alerts",
                "degraded" if overdue or stale else "ok",
                f"{overdue} CAPA action(s) past due, {stale} incident(s) open over a month",
                overdue_actions=overdue,
                stale_open_incidents=stale,
            )
        )
    if _table_exists(conn, "onboarding_cases"):
        expired = _count(conn, ONBOARDING_DOCUMENT_EXPIRY_SQL, (today,))
        reviews = _count(
            conn,
            "SELECT COUNT(*) FROM onboarding_cases "
            "WHERE status = 'approved' AND next_review_at != '' "
            "AND next_review_at < ?",
            (today,),
        )
        checks.append(
            _check(
                "onboarding_alerts",
                "degraded" if expired or reviews else "ok",
                f"{expired} required document(s) past expiry, "
                f"{reviews} case(s) past periodic review",
                expired_documents=expired,
                overdue_reviews=reviews,
            )
        )
    if _table_exists(conn, "transport_routes"):
        stale = _count(
            conn,
            TRANSPORT_ROUTE_STALE_SQL,
            (format_ts(moment - timedelta(days=1)),),
        )
        excursions = _count(
            conn,
            "SELECT COUNT(*) FROM transport_temp_checks k "
            "JOIN transport_routes r ON r.id = k.route_id "
            "WHERE (r.temp_min_milli IS NOT NULL "
            "AND k.temp_milli < r.temp_min_milli) "
            "OR (r.temp_max_milli IS NOT NULL "
            "AND k.temp_milli > r.temp_max_milli)",
        )
        checks.append(
            _check(
                "transport_alerts",
                "degraded" if stale or excursions else "ok",
                f"{stale} route(s) in progress over a day, "
                f"{excursions} temperature check(s) outside the band",
                stale_routes=stale,
                temp_excursions=excursions,
            )
        )
    return checks
