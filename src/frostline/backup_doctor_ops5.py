"""Operations findings for ``doctor`` (incidents, onboarding,
transport).

Split out of :mod:`frostline.backup_doctor_ops4` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a closed incident without its closure gate, an
approved case whose paper was not in order, a completed route
with stops still open); warnings mean operations need attention
(overdue CAPA actions, expired compliance documents, routes
still out a day after departure).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
INCIDENT_ACTION_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM incident_actions a "
    "JOIN incidents i ON i.id = a.incident_id "
    "WHERE a.status IN ('open', 'in_progress') "
    "AND i.status NOT IN ('closed', 'cancelled') AND a.due_date < ?"
)
ONBOARDING_DOCUMENT_EXPIRY_SQL = (
    "SELECT COUNT(*) FROM onboarding_documents d "
    "JOIN onboarding_cases c ON c.id = d.case_id "
    "WHERE c.status IN ('approved', 'suspended') "
    "AND d.required = 1 AND d.status = 'verified' "
    "AND d.expires_at != '' AND d.expires_at < ?"
)


def ops5_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Incident, onboarding, and transport findings."""

    check, _now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "incidents"):
        check(
            "error",
            "incident_incoherent",
            "incidents whose status, stamps, effectiveness, or site/chamber links disagree",
            "SELECT COUNT(*) FROM incidents i "
            "LEFT JOIN chambers ch ON ch.id = i.chamber_id WHERE "
            "i.occurred_at > i.reported_at "
            "OR (i.effectiveness_result = '') "
            "!= (i.effectiveness_checked_at = '') "
            "OR (i.status = 'closed') != (i.closed_at != '') "
            "OR (i.status = 'closed' AND i.effectiveness_result != 'pass') "
            "OR (i.status = 'awaiting_verification' "
            "AND i.effectiveness_result = 'pass') "
            "OR (i.status = 'cancelled') != (i.cancel_reason != '') "
            "OR (i.site_id IS NOT NULL AND ch.site_id IS NOT NULL "
            "AND i.site_id != ch.site_id)",
        )
        check(
            "error",
            "incident_closure_gate",
            "closed or awaiting-verification incidents without a "
            "root cause, a completed action, or with actions open",
            "SELECT COUNT(*) FROM incidents i "
            "WHERE i.status IN ('closed', 'awaiting_verification') AND ("
            "i.root_cause = '' "
            "OR NOT EXISTS (SELECT 1 FROM incident_actions a "
            "WHERE a.incident_id = i.id AND a.status = 'completed') "
            "OR EXISTS (SELECT 1 FROM incident_actions a "
            "WHERE a.incident_id = i.id "
            "AND a.status IN ('open', 'in_progress')))",
        )
        check(
            "error",
            "incident_child_incoherent",
            "timeline entries predating their incident, or actions "
            "whose status and stamps disagree",
            "SELECT (SELECT COUNT(*) FROM incident_timeline t "
            "JOIN incidents i ON i.id = t.incident_id "
            "WHERE t.entry_at < i.occurred_at) "
            "+ (SELECT COUNT(*) FROM incident_actions WHERE "
            "(status = 'completed') != (completed_at != '') "
            "OR (status = 'cancelled') != (cancel_reason != ''))",
        )
        check(
            "warning",
            "incident_action_overdue",
            "CAPA actions past their due date on open incidents",
            INCIDENT_ACTION_OVERDUE_SQL,
            (today,),
        )
        stale = format_ts(moment - timedelta(days=30))
        check(
            "warning",
            "incident_open_stale",
            "incidents still open a month after they were reported",
            "SELECT COUNT(*) FROM incidents "
            "WHERE status IN ('open', 'investigating') "
            "AND reported_at < ?",
            (stale,),
        )

    if _table_exists(conn, "onboarding_cases"):
        check(
            "error",
            "onboarding_case_incoherent",
            "onboarding cases whose status, stamps, reasons, or live-case uniqueness disagree",
            "SELECT (SELECT COUNT(*) FROM onboarding_cases WHERE "
            "(status = 'draft' AND (submitted_at != '' "
            "OR decided_at != '' OR approved_at != '' "
            "OR suspended_at != '')) "
            "OR (status = 'in_review' AND (submitted_at = '' "
            "OR decided_at != '' OR approved_at != '' "
            "OR suspended_at != '')) "
            "OR (status = 'approved' AND (submitted_at = '' "
            "OR decided_at = '' OR approved_at = '' "
            "OR suspended_at != '' OR risk_rating = '')) "
            "OR (status = 'suspended' AND (submitted_at = '' "
            "OR decided_at = '' OR approved_at = '' "
            "OR suspended_at = '' OR suspension_reason = '' "
            "OR risk_rating = '')) "
            "OR (status = 'rejected' AND (decided_at = '' "
            "OR approved_at != '' OR suspended_at != '' "
            "OR decision_reason = '')) "
            "OR (status != 'rejected' AND decision_reason != '')) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM onboarding_cases "
            "WHERE status != 'rejected' "
            "GROUP BY customer_id HAVING COUNT(*) > 1))",
        )
        check(
            "error",
            "onboarding_document_incoherent",
            "onboarding documents whose status, stamps, reasons, or expiry dates disagree",
            "SELECT COUNT(*) FROM onboarding_documents WHERE "
            "(status = 'verified') != (verified_at != '') "
            "OR (status = 'verified' AND requires_expiry = 1 "
            "AND expires_at = '') "
            "OR (status = 'rejected') != (rejection_reason != '') "
            "OR (status = 'waived') != (waiver_reason != '') "
            "OR (issued_at != '' AND expires_at != '' "
            "AND expires_at < issued_at)",
        )
        check(
            "error",
            "onboarding_approval_gate",
            "approved or suspended cases whose required documents "
            "were not verified and unexpired at approval",
            "SELECT COUNT(*) FROM onboarding_cases c "
            "WHERE c.status IN ('approved', 'suspended') AND EXISTS ("
            "SELECT 1 FROM onboarding_documents d "
            "WHERE d.case_id = c.id AND d.required = 1 AND ("
            "d.status NOT IN ('verified', 'waived') "
            "OR (d.status = 'verified' AND d.expires_at != '' "
            "AND d.expires_at < substr(c.approved_at, 1, 10))))",
        )
        check(
            "warning",
            "onboarding_document_expired",
            "verified required documents past expiry on live cases",
            ONBOARDING_DOCUMENT_EXPIRY_SQL,
            (today,),
        )
        check(
            "warning",
            "onboarding_review_overdue",
            "approved cases past their periodic review date",
            "SELECT COUNT(*) FROM onboarding_cases "
            "WHERE status = 'approved' AND next_review_at != '' "
            "AND next_review_at < ?",
            (today,),
        )

    _transport_findings(conn, check, moment=moment)


# Transport findings live in backup_doctor_ops5_transport;
# re-exported here so existing imports keep working.
from frostline.backup_doctor_ops5_transport import (  # noqa: E402
    TRANSPORT_ROUTE_STALE_SQL as TRANSPORT_ROUTE_STALE_SQL,  # noqa: PLC0414
)
from frostline.backup_doctor_ops5_transport import _transport_findings  # noqa: E402
