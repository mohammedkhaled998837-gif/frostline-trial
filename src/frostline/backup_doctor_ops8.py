"""Operations findings for ``doctor`` (permits, documents, risks).

Split out of :mod:`frostline.backup_doctor_ops7` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a live permit with no confirmed controls, a
document whose version ledger skips a number, a risk whose
residual judgement is not its latest review); warnings mean
operations need attention (live permits past their window,
document reviews and dispositions due, risk reviews overdue).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
PERMIT_EXPIRED_SQL = (
    "SELECT COUNT(*) FROM permits WHERE status IN "
    "('issued', 'active', 'suspended') AND valid_until < ?"
)
PERMIT_EXPIRING_SQL = (
    "SELECT COUNT(*) FROM permits WHERE status IN "
    "('issued', 'active', 'suspended') AND valid_until >= ? "
    "AND valid_until <= ?"
)
DOCUMENT_REVIEW_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM documents WHERE status = 'approved' "
    "AND review_due_date != '' AND review_due_date < ?"
)
DOCUMENT_DISPOSITION_DUE_SQL = (
    "SELECT COUNT(*) FROM documents d "
    "JOIN document_retention_policies p ON p.category = d.category "
    "WHERE d.status = 'obsolete' AND d.disposed_date = '' "
    "AND d.legal_hold = 0 AND date(d.obsolete_date, "
    "'+' || p.retention_years || ' years') <= ?"
)
DOCUMENT_ACK_OUTSTANDING_SQL = (
    "SELECT COUNT(*) FROM document_acknowledgements a "
    "JOIN documents d ON d.id = a.document_id "
    "WHERE a.version_no = d.current_version "
    "AND a.acknowledged_at = '' AND d.status = 'approved'"
)
RISK_REVIEW_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM risks WHERE status != 'closed' AND next_review_date < ?"
)
RISK_ACTION_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM risk_actions WHERE status IN ('open', 'in_progress') AND due_date < ?"
)
RISK_EXTREME_SQL = (
    "SELECT COUNT(*) FROM risks WHERE status NOT IN "
    "('closed', 'accepted') AND COALESCE(residual_score, "
    "inherent_score) >= 15"
)


def ops8_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Permit, document, and risk findings."""

    check, now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "permits"):
        check(
            "error",
            "permit_incoherent",
            "permits whose status, stamps, window, or issue gate disagree",
            "SELECT (SELECT COUNT(*) FROM permits WHERE "
            "valid_until <= valid_from "
            "OR lower(issuer) = lower(acceptor) "
            "OR (status NOT IN ('draft', 'cancelled') AND issued_at = '') "
            "OR (status = 'draft' AND issued_at != '') "
            "OR (status IN ('active', 'suspended') AND accepted_at = '') "
            "OR (status IN ('draft', 'issued', 'cancelled') "
            "AND accepted_at != '') "
            "OR (status = 'suspended') != (suspended_at != '') "
            "OR (status = 'suspended') != (suspension_reason != '') "
            "OR (status = 'closed') != (closed_at != '') "
            "OR (status = 'closed' AND handback_note = '') "
            "OR (status = 'cancelled') != (cancel_reason != '') "
            "OR (status NOT IN ('draft', 'cancelled') AND ("
            "NOT EXISTS (SELECT 1 FROM permit_hazards h "
            "WHERE h.permit_id = permits.id) "
            "OR NOT EXISTS (SELECT 1 FROM permit_controls c "
            "WHERE c.permit_id = permits.id) "
            "OR EXISTS (SELECT 1 FROM permit_controls c "
            "WHERE c.permit_id = permits.id "
            "AND c.confirmed_at = '')))) "
            "+ (SELECT COUNT(*) FROM permit_isolations WHERE "
            "(restored_at != '' AND (isolated_at = '' "
            "OR restored_at < isolated_at)) "
            "OR (isolated_at = '') != (isolated_by = '') "
            "OR (restored_at = '') != (restored_by = '')) "
            "+ (SELECT COUNT(*) FROM permits a JOIN permits b "
            "ON b.chamber_id = a.chamber_id AND b.id > a.id "
            "WHERE a.chamber_id IS NOT NULL "
            "AND a.status IN ('issued', 'active', 'suspended') "
            "AND b.status IN ('issued', 'active', 'suspended') "
            "AND a.valid_from < b.valid_until "
            "AND b.valid_from < a.valid_until)",
        )
        check(
            "warning",
            "permit_expired_live",
            "live permits past their validity window",
            PERMIT_EXPIRED_SQL,
            (now,),
        )
        check(
            "warning",
            "permit_expiring",
            "live permits expiring within 24 hours",
            PERMIT_EXPIRING_SQL,
            (now, format_ts(moment + timedelta(hours=24))),
        )

    if _table_exists(conn, "documents"):
        check(
            "error",
            "document_incoherent",
            "documents whose status, hold, disposition, or versions disagree",
            "SELECT (SELECT COUNT(*) FROM documents WHERE "
            "(status = 'approved' AND (approved_at = '' "
            "OR effective_date = '')) "
            "OR (approved_at = '') != (approved_by = '') "
            "OR (effective_date = '') != (review_due_date = '') "
            "OR (status = 'obsolete') != (obsolete_date != '') "
            "OR (legal_hold = 1 AND (legal_hold_reason = '' "
            "OR legal_hold_at = '')) "
            "OR (legal_hold = 0 AND (legal_hold_reason != '' "
            "OR legal_hold_at != '')) "
            "OR (disposed_date != '' AND (status != 'obsolete' "
            "OR legal_hold = 1 OR disposition_method = '' "
            "OR disposed_by = '' "
            "OR disposed_date < obsolete_date)) "
            "OR (disposed_date = '' AND (disposition_method != '' "
            "OR disposed_by != '')) "
            "OR (SELECT COUNT(*) FROM document_versions v "
            "WHERE v.document_id = documents.id) "
            "!= documents.current_version "
            "OR EXISTS (SELECT 1 FROM document_versions v "
            "WHERE v.document_id = documents.id AND ("
            "(v.version_no < documents.current_version "
            "AND v.superseded_at = '') "
            "OR (v.version_no = documents.current_version "
            "AND v.superseded_at != '') "
            "OR v.version_no > documents.current_version))) "
            "+ (SELECT COUNT(*) FROM document_acknowledgements a "
            "WHERE a.acknowledged_at != '' "
            "AND a.acknowledged_at < a.required_at "
            "OR NOT EXISTS (SELECT 1 FROM document_versions v "
            "WHERE v.document_id = a.document_id "
            "AND v.version_no = a.version_no))",
        )
        check(
            "warning",
            "document_review_overdue",
            "approved documents past their review due date",
            DOCUMENT_REVIEW_OVERDUE_SQL,
            (today,),
        )
        check(
            "warning",
            "document_disposition_due",
            "obsolete documents whose retention has run out",
            DOCUMENT_DISPOSITION_DUE_SQL,
            (today,),
        )
        check(
            "warning",
            "document_ack_outstanding",
            "current-version acknowledgements still outstanding",
            DOCUMENT_ACK_OUTSTANDING_SQL,
        )

    if _table_exists(conn, "risks"):
        check(
            "error",
            "risk_incoherent",
            "risks whose scores, status, or review history disagree",
            "SELECT (SELECT COUNT(*) FROM risks WHERE "
            "inherent_score != inherent_likelihood * inherent_impact "
            "OR (residual_score IS NULL) "
            "!= (residual_likelihood IS NULL) "
            "OR (residual_score IS NOT NULL AND residual_score "
            "!= residual_likelihood * residual_impact) "
            "OR (status = 'identified') != (residual_score IS NULL) "
            "OR (residual_score IS NULL) != (last_reviewed_on = '') "
            "OR (last_reviewed_on != '' "
            "AND last_reviewed_on < identified_on) "
            "OR (status = 'accepted') != (accepted_at != '') "
            "OR (status = 'accepted' AND (accepted_by = '' "
            "OR acceptance_note = '')) "
            "OR (status = 'closed') != (closed_at != '') "
            "OR (residual_score IS NULL AND EXISTS ("
            "SELECT 1 FROM risk_reviews v WHERE v.risk_id = risks.id)) "
            "OR (residual_score IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM risk_reviews v WHERE v.risk_id = risks.id "
            "AND v.likelihood = risks.residual_likelihood "
            "AND v.impact = risks.residual_impact "
            "AND v.reviewed_on = risks.last_reviewed_on))) "
            "+ (SELECT COUNT(*) FROM risk_reviews WHERE "
            "score != likelihood * impact) "
            "+ (SELECT COUNT(*) FROM risk_actions WHERE "
            "(status = 'completed') != (completed_at != '') "
            "OR (status = 'cancelled') != (cancel_reason != '') "
            "OR (target_likelihood IS NULL) "
            "!= (target_impact IS NULL))",
        )
        check(
            "warning",
            "risk_review_overdue",
            "risks past their next review date",
            RISK_REVIEW_OVERDUE_SQL,
            (today,),
        )
        check(
            "warning",
            "risk_action_overdue",
            "treatment actions past their due date",
            RISK_ACTION_OVERDUE_SQL,
            (today,),
        )
        check(
            "warning",
            "risk_extreme",
            "extreme risks neither accepted nor closed",
            RISK_EXTREME_SQL,
        )
