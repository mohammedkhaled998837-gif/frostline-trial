"""Operations checks for the health verdict (budgets, training,
visitors).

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
from frostline.backup_doctor_ops7 import (
    BUDGET_DRAFT_STALE_SQL,
    TRAINING_EXPIRING_SQL,
    VISIT_OVERSTAY_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops7_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Budget, training, and visitor red flags."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "budgets"):
        drafts = _count(conn, BUDGET_DRAFT_STALE_SQL, (int(today[:4]),))
        unbudgeted = _count(
            conn,
            "SELECT COUNT(*) FROM budget_actuals a WHERE NOT EXISTS ("
            "SELECT 1 FROM budget_lines l WHERE l.budget_id = a.budget_id "
            "AND l.cost_centre_id = a.cost_centre_id "
            "AND l.category = a.category AND l.month = a.month)",
        )
        checks.append(
            _check(
                "budgets_alerts",
                "degraded" if drafts or unbudgeted else "ok",
                f"{drafts} draft budget(s) for a year under way, "
                f"{unbudgeted} unbudgeted actual posting(s)",
                draft_budgets=drafts,
                unbudgeted_actuals=unbudgeted,
            )
        )
    if _table_exists(conn, "training_courses"):
        horizon = format_ts(moment + timedelta(days=30))[:10]
        expiring = _count(conn, TRAINING_EXPIRING_SQL, (horizon,))
        unmarked = _count(
            conn,
            "SELECT COUNT(*) FROM training_sessions s WHERE "
            "s.status = 'scheduled' AND s.scheduled_on < ? AND EXISTS ("
            "SELECT 1 FROM training_enrolments e "
            "WHERE e.session_id = s.id AND e.status = 'enrolled')",
            (today,),
        )
        checks.append(
            _check(
                "training_alerts",
                "degraded" if expiring or unmarked else "ok",
                f"{expiring} competency record(s) expired or expiring "
                f"within 30 days, {unmarked} past session(s) unmarked",
                expiring_competencies=expiring,
                unmarked_sessions=unmarked,
            )
        )
    if _table_exists(conn, "visitor_companies"):
        overstays = _count(conn, VISIT_OVERSTAY_SQL, (format_ts(moment),))
        horizon = format_ts(moment + timedelta(days=30))[:10]
        insurance = _count(
            conn,
            "SELECT COUNT(*) FROM visitor_companies WHERE "
            "status = 'approved' AND kind = 'contractor' AND ("
            "insurance_expiry = '' OR insurance_expiry <= ?)",
            (horizon,),
        )
        checks.append(
            _check(
                "visitors_alerts",
                "degraded" if overstays or insurance else "ok",
                f"{overstays} visitor(s) overstaying, {insurance} "
                "approved contractor(s) with insurance expiring",
                overstays=overstays,
                insurance_expiring=insurance,
            )
        )
    return checks
