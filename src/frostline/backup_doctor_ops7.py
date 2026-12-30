"""Operations findings for ``doctor`` (budgets, training,
visitors).

Split out of :mod:`frostline.backup_doctor_ops6` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a locked budget whose revision ledger does not
end in its locking entry, a completed session with unmarked
enrolments, a checked-in visit with no badge); warnings mean
operations need attention (a draft budget for a year already
under way, competencies expiring, visitors overstaying).
Company approval and insurance are current state, so a past
check-in is never judged against today's company record here.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
BUDGET_DRAFT_STALE_SQL = "SELECT COUNT(*) FROM budgets WHERE status = 'draft' AND year <= ?"
TRAINING_EXPIRING_SQL = (
    "SELECT COUNT(*) FROM training_competencies t WHERE "
    "t.expires_on != '' AND t.expires_on <= ? AND NOT EXISTS ("
    "SELECT 1 FROM training_competencies newer WHERE "
    "newer.worker_id = t.worker_id AND newer.course_id = t.course_id "
    "AND newer.achieved_on > t.achieved_on)"
)
VISIT_OVERSTAY_SQL = (
    "SELECT COUNT(*) FROM visits WHERE status = 'checked_in' AND expected_until < ?"
)


def ops7_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Budget, training, and visitor findings."""

    check, now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "budgets"):
        check(
            "error",
            "budget_incoherent",
            "budgets whose status, approval, or locking stamps disagree",
            "SELECT COUNT(*) FROM budgets WHERE "
            "(status = 'draft') != (approved_at = '') "
            "OR (status = 'locked') != (locked_at != '') "
            "OR (locked_at != '' AND locked_at < approved_at) "
            "OR (status != 'draft' AND NOT EXISTS ("
            "SELECT 1 FROM budget_lines l WHERE l.budget_id = budgets.id))",
        )
        check(
            "error",
            "budget_ledger_incoherent",
            "revision ledgers with gaps or shape errors, or actuals on a draft",
            "SELECT (SELECT COUNT(*) FROM budgets b WHERE "
            "(SELECT COUNT(*) FROM budget_revisions r "
            "WHERE r.budget_id = b.id) != COALESCE(("
            "SELECT MAX(revision_no) FROM budget_revisions r "
            "WHERE r.budget_id = b.id), 0) "
            "OR (b.status = 'draft' AND EXISTS ("
            "SELECT 1 FROM budget_revisions r WHERE r.budget_id = b.id "
            "AND r.kind IN ('approved', 'locked'))) "
            "OR (b.status != 'draft' AND (SELECT COUNT(*) "
            "FROM budget_revisions r WHERE r.budget_id = b.id "
            "AND r.kind = 'approved') != 1) "
            "OR (b.status = 'locked' AND (SELECT COUNT(*) "
            "FROM budget_revisions r WHERE r.budget_id = b.id "
            "AND r.kind = 'locked') != 1) "
            "OR (b.status != 'locked' AND EXISTS ("
            "SELECT 1 FROM budget_revisions r WHERE r.budget_id = b.id "
            "AND r.kind = 'locked'))) "
            "+ (SELECT COUNT(*) FROM budget_revisions WHERE "
            "(kind IN ('line_set', 'line_removed') AND ("
            "cost_centre_code = '' OR category = '' "
            "OR month NOT BETWEEN 1 AND 12)) "
            "OR (kind = 'line_set' AND new_amount_cents IS NULL) "
            "OR (kind = 'line_removed' AND (old_amount_cents IS NULL "
            "OR new_amount_cents IS NOT NULL)) "
            "OR (kind IN ('approved', 'locked') AND ("
            "cost_centre_code != '' OR category != '' OR month != 0 "
            "OR old_amount_cents IS NOT NULL "
            "OR new_amount_cents IS NOT NULL))) "
            "+ (SELECT COUNT(*) FROM budget_actuals a "
            "JOIN budgets b ON b.id = a.budget_id "
            "WHERE b.status = 'draft' OR a.amount_cents = 0)",
        )
        check(
            "warning",
            "budget_draft_stale",
            "draft budgets for the current or a past year",
            BUDGET_DRAFT_STALE_SQL,
            (int(today[:4]),),
        )
        check(
            "warning",
            "budget_unbudgeted_spend",
            "actual postings where no budget line plans the spend",
            "SELECT COUNT(*) FROM budget_actuals a WHERE NOT EXISTS ("
            "SELECT 1 FROM budget_lines l WHERE l.budget_id = a.budget_id "
            "AND l.cost_centre_id = a.cost_centre_id "
            "AND l.category = a.category AND l.month = a.month)",
        )

    if _table_exists(conn, "training_courses"):
        check(
            "error",
            "training_course_incoherent",
            "retired courses still holding scheduled sessions, or role overflow",
            "SELECT (SELECT COUNT(*) FROM training_courses c WHERE "
            "c.status = 'retired' AND EXISTS ("
            "SELECT 1 FROM training_sessions s WHERE s.course_id = c.id "
            "AND s.status = 'scheduled')) "
            "+ (SELECT COUNT(*) FROM (SELECT course_id FROM "
            "training_course_roles GROUP BY course_id "
            "HAVING COUNT(*) > 50))",
        )
        check(
            "error",
            "training_session_incoherent",
            "sessions whose completion, enrolments, or seats disagree",
            "SELECT (SELECT COUNT(*) FROM training_sessions s WHERE "
            "(s.status = 'completed') != (s.completed_on != '') "
            "OR (s.status = 'cancelled') != (s.cancelled_reason != '') "
            "OR (s.completed_on != '' AND s.completed_on < s.scheduled_on) "
            "OR (SELECT COUNT(*) FROM training_enrolments e "
            "WHERE e.session_id = s.id AND e.status != 'cancelled') "
            "> s.capacity "
            "OR (s.status = 'completed' AND EXISTS ("
            "SELECT 1 FROM training_enrolments e "
            "WHERE e.session_id = s.id AND e.status = 'enrolled')) "
            "OR (s.status = 'cancelled' AND EXISTS ("
            "SELECT 1 FROM training_enrolments e "
            "WHERE e.session_id = s.id AND e.status != 'cancelled'))) "
            "+ (SELECT COUNT(*) FROM training_enrolments e "
            "JOIN training_sessions s ON s.id = e.session_id "
            "JOIN training_courses c ON c.id = s.course_id WHERE "
            "(e.status != 'attended' AND (e.assessment != '' "
            "OR e.score_percent IS NOT NULL)) "
            "OR (s.status = 'completed' AND c.assessment_required = 1 "
            "AND e.status = 'attended' AND e.assessment = '') "
            "OR (c.assessment_required = 0 AND e.assessment != '') "
            "OR (e.status = 'enrolled') != (e.marked_at = ''))",
        )
        check(
            "error",
            "training_competency_incoherent",
            "competencies whose expiry or session source disagrees",
            "SELECT COUNT(*) FROM training_competencies t "
            "LEFT JOIN training_sessions s ON s.id = t.session_id WHERE "
            "(t.expires_on != '' AND t.expires_on <= t.achieved_on) "
            "OR (t.source = 'session') != (t.session_id IS NOT NULL) "
            "OR (t.source = 'session' AND (s.status != 'completed' "
            "OR s.course_id != t.course_id "
            "OR t.achieved_on != s.completed_on "
            "OR NOT EXISTS (SELECT 1 FROM training_enrolments e "
            "JOIN training_courses c ON c.id = t.course_id "
            "WHERE e.session_id = t.session_id "
            "AND e.worker_id = t.worker_id "
            "AND e.status = 'attended' "
            "AND (c.assessment_required = 0 "
            "OR e.assessment = 'pass'))))",
        )
        horizon = format_ts(moment + timedelta(days=30))[:10]
        check(
            "warning",
            "training_competency_expiring",
            "latest competencies expired or expiring within 30 days",
            TRAINING_EXPIRING_SQL,
            (horizon,),
        )
        check(
            "warning",
            "training_session_unmarked",
            "scheduled sessions past their date with enrolments standing",
            "SELECT COUNT(*) FROM training_sessions s WHERE "
            "s.status = 'scheduled' AND s.scheduled_on < ? AND EXISTS ("
            "SELECT 1 FROM training_enrolments e "
            "WHERE e.session_id = s.id AND e.status = 'enrolled')",
            (today,),
        )

    if _table_exists(conn, "visitor_companies"):
        check(
            "error",
            "visitor_company_incoherent",
            "companies whose approval stamp disagrees with their status",
            "SELECT COUNT(*) FROM visitor_companies WHERE "
            "(status = 'approved' AND approved_at = '') "
            "OR (status = 'pending' AND approved_at != '')",
        )
        check(
            "error",
            "visit_incoherent",
            "visits whose status, stamps, badge, or gate record disagree",
            "SELECT (SELECT COUNT(*) FROM visits WHERE "
            "expected_until <= expected_from "
            "OR (status IN ('checked_in', 'checked_out') AND ("
            "checked_in_at = '' OR badge_number = '' "
            "OR induction_ack_at = '')) "
            "OR (status = 'checked_out') != (checked_out_at != '') "
            "OR (status IN ('expected', 'cancelled', 'no_show') "
            "AND checked_in_at != '') "
            "OR (induction_ack_at != '' AND checked_in_at != '' "
            "AND induction_ack_at > checked_in_at) "
            "OR (checked_out_at != '' AND checked_out_at < checked_in_at) "
            "OR (cancel_reason != '' "
            "AND status NOT IN ('cancelled', 'no_show'))) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM visits "
            "WHERE status = 'checked_in' "
            "GROUP BY lower(visitor_name), company_id "
            "HAVING COUNT(*) > 1))",
        )
        check(
            "warning",
            "visit_overstay",
            "checked-in visitors past their expected departure",
            VISIT_OVERSTAY_SQL,
            (now,),
        )
        horizon = format_ts(moment + timedelta(days=30))[:10]
        check(
            "warning",
            "visitor_insurance_expiring",
            "approved contractors with insurance missing, expired, or expiring within 30 days",
            "SELECT COUNT(*) FROM visitor_companies WHERE "
            "status = 'approved' AND kind = 'contractor' AND ("
            "insurance_expiry = '' OR insurance_expiry <= ?)",
            (horizon,),
        )
