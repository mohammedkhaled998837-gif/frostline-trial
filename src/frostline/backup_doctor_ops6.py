"""Operations findings for ``doctor`` (scheduling, assets,
service desk).

Split out of :mod:`frostline.backup_doctor_ops5` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a pattern whose days do not fill its cycle, a
leave entry its request does not cover, a disposed asset whose
stamps disagree, a ticket whose first response is not in its
thread); warnings mean operations need attention (leave still
pending past its start, assets past their useful life, tickets
breaching SLA).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
SCHEDULING_LEAVE_PENDING_SQL = (
    "SELECT COUNT(*) FROM scheduling_leave_requests WHERE status = 'pending' AND starts_on < ?"
)
ASSET_PAST_LIFE_SQL = (
    "SELECT COUNT(*) FROM fixed_assets WHERE status = 'active' "
    "AND date(acquired_on, '+' || useful_life_months || ' months') < ?"
)
SERVICEDESK_SLA_BREACH_SQL = (
    "SELECT COUNT(*) FROM service_tickets "
    "WHERE status IN ('open', 'in_progress', 'waiting') AND ("
    "resolution_due_at < ? "
    "OR (first_response_at = '' AND response_due_at < ?))"
)


def ops6_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Scheduling, asset, and service-desk findings."""

    check, now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "scheduling_patterns"):
        check(
            "error",
            "scheduling_pattern_incoherent",
            "rota patterns whose retired stamp or day rows disagree with their cycle",
            "SELECT COUNT(*) FROM scheduling_patterns p WHERE "
            "(p.status = 'retired') != (p.retired_at != '') "
            "OR (SELECT COUNT(*) FROM scheduling_pattern_days d "
            "WHERE d.pattern_id = p.id) != p.cycle_days "
            "OR EXISTS (SELECT 1 FROM scheduling_pattern_days d "
            "WHERE d.pattern_id = p.id AND d.day_index >= p.cycle_days)",
        )
        check(
            "error",
            "scheduling_entry_incoherent",
            "roster entries whose stamps, assignment, or leave link disagree",
            "SELECT COUNT(*) FROM scheduling_roster_entries e "
            "LEFT JOIN scheduling_assignments a ON a.id = e.assignment_id "
            "LEFT JOIN scheduling_leave_requests lr "
            "ON lr.id = e.leave_request_id WHERE "
            "e.ends_at <= e.starts_at "
            "OR (e.status = 'cancelled') != (e.cancelled_at != '') "
            "OR (e.status = 'leave') != (e.leave_request_id IS NOT NULL) "
            "OR (a.id IS NOT NULL AND a.worker_id != e.worker_id) "
            "OR (lr.id IS NOT NULL AND (lr.worker_id != e.worker_id "
            "OR lr.status != 'approved' "
            "OR e.work_date < lr.starts_on OR e.work_date > lr.ends_on))",
        )
        check(
            "error",
            "scheduling_request_incoherent",
            "leave or swap requests whose dates or decision stamps disagree",
            "SELECT (SELECT COUNT(*) FROM scheduling_leave_requests WHERE "
            "ends_on < starts_on "
            "OR (status = 'pending') != (decided_at = '')) "
            "+ (SELECT COUNT(*) FROM scheduling_swap_requests WHERE "
            "entry_id = other_entry_id "
            "OR (status = 'pending') != (decided_at = '')) "
            "+ (SELECT COUNT(*) FROM scheduling_leave_ledger WHERE "
            "minutes = 0 OR (entry_kind = 'accrual' AND minutes < 0) "
            "OR (entry_kind = 'usage' AND minutes > 0) "
            "OR (period != '' AND entry_kind != 'accrual'))",
        )
        check(
            "warning",
            "scheduling_leave_pending",
            "leave requests still pending past their start date",
            SCHEDULING_LEAVE_PENDING_SQL,
            (today,),
        )
        stale = format_ts(moment - timedelta(days=14))
        check(
            "warning",
            "scheduling_swap_stale",
            "swap requests still pending a fortnight after creation",
            "SELECT COUNT(*) FROM scheduling_swap_requests "
            "WHERE status = 'pending' AND created_at < ?",
            (stale,),
        )

    if _table_exists(conn, "fixed_assets"):
        check(
            "error",
            "asset_incoherent",
            "fixed assets whose status, disposal stamps, method, or values disagree",
            "SELECT COUNT(*) FROM fixed_assets WHERE "
            "salvage_cents >= cost_cents "
            "OR (method = 'declining_balance') != (declining_rate_bp > 0) "
            "OR (status = 'disposed') != (disposed_on != '') "
            "OR (status = 'disposed') != (disposal_kind != '') "
            "OR (status = 'disposed') != (gain_loss_cents IS NOT NULL) "
            "OR (disposed_on != '' AND disposed_on < acquired_on)",
        )
        check(
            "error",
            "asset_revaluation_incoherent",
            "revaluations whose delta, month, or book values disagree",
            "SELECT (SELECT COUNT(*) FROM asset_revaluations r "
            "JOIN fixed_assets a ON a.id = r.asset_id WHERE "
            "r.delta_cents != r.new_book_cents - r.previous_book_cents "
            "OR r.new_book_cents < a.salvage_cents "
            "OR r.revalued_on < a.acquired_on) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM asset_revaluations "
            "GROUP BY asset_id, substr(revalued_on, 1, 7) "
            "HAVING COUNT(*) > 1))",
        )
        check(
            "warning",
            "asset_past_useful_life",
            "active assets past the end of their useful life",
            ASSET_PAST_LIFE_SQL,
            (today,),
        )

    if _table_exists(conn, "service_tickets"):
        check(
            "error",
            "servicedesk_ticket_incoherent",
            "tickets whose status, stamps, deadlines, or CSAT disagree",
            "SELECT COUNT(*) FROM service_tickets WHERE "
            "response_due_at < opened_at "
            "OR resolution_due_at < response_due_at "
            "OR (status IN ('open', 'in_progress', 'waiting') "
            "AND (resolved_at != '' OR closed_at != '')) "
            "OR (status = 'resolved' "
            "AND (resolved_at = '' OR closed_at != '')) "
            "OR (status = 'closed' AND closed_at = '') "
            "OR (csat_score IS NULL) != (csat_at = '') "
            "OR (first_response_at != '' AND first_response_at < opened_at)",
        )
        check(
            "error",
            "servicedesk_message_incoherent",
            "ticket messages predating opening, with role/kind "
            "mismatch, or a first response outside the thread",
            "SELECT (SELECT COUNT(*) FROM service_ticket_messages m "
            "JOIN service_tickets t ON t.id = m.ticket_id WHERE "
            "m.entry_at < t.opened_at "
            "OR (m.kind = 'system') != (m.author_role = 'system') "
            "OR (m.kind = 'internal' AND m.author_role != 'agent')) "
            "+ (SELECT COUNT(*) FROM service_tickets t WHERE "
            "t.first_response_at != COALESCE((SELECT MIN(m.entry_at) "
            "FROM service_ticket_messages m WHERE m.ticket_id = t.id "
            "AND m.kind = 'public' AND m.author_role = 'agent'), ''))",
        )
        check(
            "warning",
            "servicedesk_sla_breach",
            "active tickets past their response or resolution deadline",
            SERVICEDESK_SLA_BREACH_SQL,
            (now, now),
        )
        stale = format_ts(moment - timedelta(days=7))
        check(
            "warning",
            "servicedesk_waiting_stale",
            "tickets waiting on the customer for over a week",
            "SELECT COUNT(*) FROM service_tickets WHERE status = 'waiting' AND updated_at < ?",
            (stale,),
        )
