"""Claims, waves, and recall checks folded into the health verdict.

Split out of :mod:`frostline.observability_health` alongside it:
each check is skipped when its tables are absent, and the stale
thresholds are shared with ``doctor`` so the two verdicts can never
disagree about what stale means.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops2 import (
    CLAIM_STALE_DAYS,
    RECALL_STALE_DAYS,
    WAVE_STALE_DAYS,
)
from frostline.timeutil import format_ts


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def ops_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Insurance, picking wave, and recall red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "insurance_policies"):
        stale_claims = _count(
            conn,
            "SELECT COUNT(*) FROM insurance_claims "
            "WHERE (status = 'draft' AND updated_at < ?) "
            "OR (status IN ('submitted', 'under_review') "
            "AND submitted_at != '' AND submitted_at < ?) "
            "OR (status IN ('approved', 'partially_approved') "
            "AND payout_cents < approved_cents "
            "AND decided_at != '' AND decided_at < ?)",
            (format_ts(moment - timedelta(days=CLAIM_STALE_DAYS)),) * 3,
        )
        dead_policy = _count(
            conn,
            "SELECT COUNT(*) FROM insurance_claims c "
            "JOIN insurance_policies p ON p.id = c.policy_id "
            "WHERE c.status IN ('draft', 'submitted', 'under_review') "
            "AND (p.status = 'cancelled' OR p.valid_to < ?)",
            (today,),
        )
        checks.append(
            _check(
                "claims_alerts",
                "degraded" if stale_claims or dead_policy else "ok",
                f"{stale_claims} claim(s) stale over "
                f"{CLAIM_STALE_DAYS} days, {dead_policy} open claim(s) "
                "under cancelled or expired policies",
                stale_claims=stale_claims,
                dead_policy_open_claims=dead_policy,
            )
        )
    if _table_exists(conn, "picking_waves"):
        stale_waves = _count(
            conn,
            "SELECT COUNT(*) FROM picking_waves "
            "WHERE (status = 'planned' AND created_at < ?) "
            "OR (status IN ('released', 'picking') "
            "AND released_at != '' AND released_at < ?)",
            (format_ts(moment - timedelta(days=WAVE_STALE_DAYS)),) * 2,
        )
        failed = _count(conn, "SELECT COUNT(*) FROM wave_orders WHERE status = 'failed'")
        checks.append(
            _check(
                "waves_alerts",
                "degraded" if stale_waves or failed else "ok",
                f"{stale_waves} wave(s) open over {WAVE_STALE_DAYS} "
                f"days, {failed} member(s) failed at release",
                stale_waves=stale_waves,
                failed_members=failed,
            )
        )
    if _table_exists(conn, "recalls"):
        stale_recalls = _count(
            conn,
            "SELECT COUNT(*) FROM recalls WHERE status = 'open' AND opened_at < ?",
            (format_ts(moment - timedelta(days=RECALL_STALE_DAYS)),),
        )
        blocked = _count(
            conn,
            "SELECT COUNT(*) FROM recall_lots WHERE containment = 'blocked'",
        )
        unnotified = _count(
            conn,
            "SELECT COUNT(*) FROM recall_exposures e "
            "JOIN recalls r ON r.id = e.recall_id "
            "WHERE r.status IN ('open', 'contained') "
            "AND e.notified_at = ''",
        )
        checks.append(
            _check(
                "recall_alerts",
                "degraded" if stale_recalls or blocked or unnotified else "ok",
                f"{stale_recalls} recall(s) open over "
                f"{RECALL_STALE_DAYS} days, {blocked} lot(s) blocked "
                f"from quarantine, {unnotified} exposure(s) unnotified",
                stale_open_recalls=stale_recalls,
                blocked_lots=blocked,
                unnotified_exposures=unnotified,
            )
        )
    return checks
