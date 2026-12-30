"""Claims, waves, and recall findings for ``doctor``.

Split out of :mod:`frostline.backup_doctor_ops` alongside it: every
check is skipped when its tables are absent, so older databases
still get a report. Errors mean the money, membership, or recovery
data itself is inconsistent (an approval past the net claimed
amount or the aggregate limit, a damage event claimed twice, a
completed wave with open members, a closed recall with units still
outstanding, a recovery ledger that disagrees with its counters);
warnings mean operations need attention (stale drafts and reviews,
unpaid approvals, failed wave members, blocked recall lots,
customers never notified).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health verdict
# can never disagree about what a stale claim means.
CLAIM_STALE_DAYS = 30
WAVE_STALE_DAYS = 7

__all__ = [
    "CLAIM_STALE_DAYS",
    "RECALL_STALE_DAYS",
    "WAVE_STALE_DAYS",
    "ops2_findings",
]


def ops2_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Insurance, picking wave, and recall findings."""

    check, _now, today = _findings_context(conn, add, moment)
    if _table_exists(conn, "insurance_policies"):
        stale = format_ts(moment - timedelta(days=CLAIM_STALE_DAYS))
        check(
            "error",
            "claim_approval_over_net",
            "claims approved above the net claimed amount",
            "SELECT COUNT(*) FROM insurance_claims c "
            "JOIN insurance_policies p ON p.id = c.policy_id "
            "WHERE c.approved_cents > MAX(0, MIN(p.limit_cents, "
            "COALESCE((SELECT SUM(l.qty_units * l.unit_value_cents) "
            "FROM insurance_claim_lines l WHERE l.claim_id = c.id), 0)) "
            "- c.deductible_cents)",
        )
        check(
            "error",
            "policy_approvals_over_limit",
            "policies whose held approvals pass the aggregate limit",
            "SELECT COUNT(*) FROM insurance_policies p WHERE "
            "(SELECT COALESCE(SUM(c.approved_cents), 0) "
            "FROM insurance_claims c WHERE c.policy_id = p.id "
            "AND c.status IN ('approved', 'partially_approved', "
            "'paid', 'closed')) > p.limit_cents",
        )
        check(
            "error",
            "claim_damage_event_double_claimed",
            "damage events carried by more than one live claim",
            "SELECT COUNT(*) FROM (SELECT l.damage_event_id "
            "FROM insurance_claim_lines l "
            "JOIN insurance_claims c ON c.id = l.claim_id "
            "WHERE l.damage_event_id IS NOT NULL "
            "AND c.status <> 'denied' "
            "GROUP BY l.damage_event_id "
            "HAVING COUNT(DISTINCT l.claim_id) > 1)",
        )
        check(
            "error",
            "claim_line_over_event_qty",
            "claim lines claiming more units than the damage event recorded",
            "SELECT COUNT(*) FROM (SELECT l.claim_id, l.damage_event_id "
            "FROM insurance_claim_lines l "
            "JOIN damage_events ev ON ev.id = l.damage_event_id "
            "GROUP BY l.claim_id, l.damage_event_id "
            "HAVING SUM(l.qty_units) > MAX(ev.qty_units))",
        )
        check(
            "error",
            "claim_outside_policy",
            "claims whose cause or incident falls outside their policy",
            "SELECT COUNT(*) FROM insurance_claims c "
            "JOIN insurance_policies p ON p.id = c.policy_id "
            "WHERE c.cause <> p.coverage_kind "
            "OR substr(c.incident_start_at, 1, 10) < p.valid_from "
            "OR substr(c.incident_end_at, 1, 10) > p.valid_to",
        )
        check(
            "warning",
            "claim_draft_stale",
            "draft claims untouched for over 30 days",
            "SELECT COUNT(*) FROM insurance_claims WHERE status = 'draft' AND updated_at < ?",
            (stale,),
        )
        check(
            "warning",
            "claim_review_stale",
            "submitted or under-review claims waiting over 30 days",
            "SELECT COUNT(*) FROM insurance_claims "
            "WHERE status IN ('submitted', 'under_review') "
            "AND submitted_at != '' AND submitted_at < ?",
            (stale,),
        )
        check(
            "warning",
            "claim_approved_unpaid_stale",
            "approved claims still unpaid 30 days after the decision",
            "SELECT COUNT(*) FROM insurance_claims "
            "WHERE status IN ('approved', 'partially_approved') "
            "AND payout_cents < approved_cents "
            "AND decided_at != '' AND decided_at < ?",
            (stale,),
        )
        check(
            "warning",
            "policy_expired_open_claims",
            "open claims under cancelled or expired policies",
            "SELECT COUNT(*) FROM insurance_claims c "
            "JOIN insurance_policies p ON p.id = c.policy_id "
            "WHERE c.status IN ('draft', 'submitted', 'under_review') "
            "AND (p.status = 'cancelled' OR p.valid_to < ?)",
            (today,),
        )

    if _table_exists(conn, "picking_waves"):
        stale = format_ts(moment - timedelta(days=WAVE_STALE_DAYS))
        check(
            "error",
            "wave_completed_open_members",
            "completed waves with members neither done nor removed",
            "SELECT COUNT(DISTINCT w.id) FROM picking_waves w "
            "JOIN wave_orders wo ON wo.wave_id = w.id "
            "WHERE w.status = 'completed' "
            "AND wo.status NOT IN ('done', 'removed')",
        )
        check(
            "error",
            "wave_cancelled_live_members",
            "cancelled waves whose members were not all removed",
            "SELECT COUNT(DISTINCT w.id) FROM picking_waves w "
            "JOIN wave_orders wo ON wo.wave_id = w.id "
            "WHERE w.status = 'cancelled' AND wo.status != 'removed'",
        )
        check(
            "error",
            "wave_planned_reserved_members",
            "planned waves holding reserved, failed, or picking members",
            "SELECT COUNT(DISTINCT w.id) FROM picking_waves w "
            "JOIN wave_orders wo ON wo.wave_id = w.id "
            "WHERE w.status = 'planned' "
            "AND wo.status NOT IN ('pending', 'removed')",
        )
        check(
            "warning",
            "wave_planned_stale",
            "waves planned over 7 days ago and never released",
            "SELECT COUNT(*) FROM picking_waves WHERE status = 'planned' AND created_at < ?",
            (stale,),
        )
        check(
            "warning",
            "wave_picking_stale",
            "released or picking waves open for over 7 days",
            "SELECT COUNT(*) FROM picking_waves "
            "WHERE status IN ('released', 'picking') "
            "AND released_at != '' AND released_at < ?",
            (stale,),
        )
        check(
            "warning",
            "wave_member_failed",
            "wave members whose release failed and still await a retry",
            "SELECT COUNT(*) FROM wave_orders WHERE status = 'failed'",
        )

    _recall_findings(conn, check, moment=moment)


# Recall findings live in backup_doctor_ops2_recalls;
# re-exported here so existing imports keep working.
from frostline.backup_doctor_ops2_recalls import (  # noqa: E402
    RECALL_STALE_DAYS,
    _recall_findings,
)
