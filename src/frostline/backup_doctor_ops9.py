"""Operations findings for ``doctor`` (portal tokens, credit FX).

Split out of :mod:`frostline.backup_doctor_ops8` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a token whose status and revocation stamps
disagree, an access log row naming another customer's token, a
usage counter that does not reconcile with the granted log, a
credit-note currency snapshot naming a currency that does not
exist); warnings mean operations need attention (active tokens
restored from a snapshot whose credential was not carried and
must be reissued, active tokens already expired or expiring
soon).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _findings_context, _table_exists
from frostline.interchange_import_portal_tokens import RESTORED_HASH_PREFIX
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
RESTORED_CREDENTIAL_SQL = (
    "SELECT COUNT(*) FROM portal_tokens WHERE status = 'active' AND token_hash LIKE ?"
)
EXPIRED_ACCESS_SQL = (
    "SELECT COUNT(*) FROM portal_tokens WHERE status = 'active' "
    "AND expires_at != '' AND expires_at <= ?"
)
EXPIRING_ACCESS_SQL = (
    "SELECT COUNT(*) FROM portal_tokens WHERE status = 'active' "
    "AND expires_at > ? AND expires_at <= ?"
)


def ops9_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Portal token and credit-note currency findings."""

    check, now, _today = _findings_context(conn, add, moment)
    # A retention sweep deletes access-log rows older than its
    # cutoff while the daily usage counters stay, so a usage day
    # the sweep fully covered can no longer reconcile against the
    # log and is exempt; the cutoff day itself is only partly
    # swept, so it still reconciles.
    swept_exemption = (
        " AND NOT EXISTS (SELECT 1 FROM retention_sweeps rs "
        "WHERE rs.target = 'portal_access_log' "
        "AND u.usage_date < substr(rs.cutoff_at, 1, 10))"
        if _table_exists(conn, "retention_sweeps")
        else ""
    )
    if _table_exists(conn, "portal_tokens"):
        check(
            "error",
            "portal_token_incoherent",
            "portal tokens, log rows, or usage counters that disagree",
            "SELECT (SELECT COUNT(*) FROM portal_tokens WHERE "  # noqa: S608 - fixed fragment
            "(status = 'revoked') != (revoked_at != '') "
            "OR (status = 'active' AND (revoked_by != '' "
            "OR revoke_reason != '')) "
            "OR (expires_at != '' AND expires_at <= created_at) "
            "OR (last_used_at != '' AND last_used_at < created_at) "
            "OR (revoked_at != '' AND revoked_at < created_at) "
            "OR scopes = '' "
            "OR scopes LIKE '% %') "
            "+ (SELECT COUNT(*) FROM portal_access_log l "
            "LEFT JOIN portal_tokens t ON t.id = l.token_id "
            "WHERE (l.outcome = 'granted') != (l.reason = '') "
            "OR (l.token_id IS NULL AND l.reason != 'unknown_token') "
            "OR (l.token_id IS NOT NULL AND l.customer_id IS NOT NULL "
            "AND l.customer_id != t.customer_id) "
            "OR (l.token_id IS NOT NULL "
            "AND l.accessed_at < t.created_at)) "
            "+ (SELECT COUNT(*) FROM portal_token_usage u "
            "JOIN portal_tokens t ON t.id = u.token_id "
            "WHERE u.usage_date < substr(t.created_at, 1, 10) "
            "OR (u.request_count != ("
            "SELECT COUNT(*) FROM portal_access_log l "
            "WHERE l.token_id = u.token_id "
            "AND l.outcome = 'granted' "
            "AND substr(l.accessed_at, 1, 10) = u.usage_date)" + swept_exemption + "))",
        )
        check(
            "warning",
            "portal_token_credential_not_restored",
            "active portal tokens restored from a snapshot whose "
            "credential was not carried; reissue them",
            RESTORED_CREDENTIAL_SQL,
            (RESTORED_HASH_PREFIX + "%",),
        )
        check(
            "warning",
            "portal_token_expired",
            "active portal tokens past their expiry",
            EXPIRED_ACCESS_SQL,
            (now,),
        )
        check(
            "warning",
            "portal_token_expiring",
            "active portal tokens expiring within 30 days",
            EXPIRING_ACCESS_SQL,
            (now, format_ts(moment + timedelta(days=30))),
        )

    if _table_exists(conn, "credit_note_currencies"):
        check(
            "error",
            "credit_note_currency_incoherent",
            "credit-note currency snapshots that disagree with their note or currencies",
            "SELECT COUNT(*) FROM credit_note_currencies cc "
            "JOIN credit_notes n ON n.id = cc.credit_note_id "
            "WHERE cc.amount_base_cents < 0 "
            "OR NOT EXISTS (SELECT 1 FROM currencies c "
            "WHERE c.code = cc.currency_code) "
            "OR NOT EXISTS (SELECT 1 FROM currencies c "
            "WHERE c.code = cc.base_currency_code)",
        )
