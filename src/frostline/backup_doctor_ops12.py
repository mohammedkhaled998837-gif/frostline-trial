"""Operations findings for ``doctor`` (api keys, retention).

Split out of :mod:`frostline.backup_doctor_ops11` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a key whose status, expiry, and usage evidence
disagree, a retention sweep whose cutoff or batch arithmetic
disagrees, a ledgered sweep for the archive-only readings
target); warnings mean operations need attention (active keys
restored from a snapshot whose credential was not carried and
must be reissued, active keys already expired or expiring soon,
retention policies paused so long they were probably forgotten).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.interchange_import_api_keys import RESTORED_KEY_HASH_PREFIX
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
RESTORED_KEY_SQL = "SELECT COUNT(*) FROM api_keys WHERE status = 'active' AND key_hash LIKE ?"
EXPIRED_KEY_SQL = (
    "SELECT COUNT(*) FROM api_keys WHERE status = 'active' AND expires_at != '' AND expires_at <= ?"
)
EXPIRING_KEY_SQL = (
    "SELECT COUNT(*) FROM api_keys WHERE status = 'active' AND expires_at > ? AND expires_at <= ?"
)
PAUSED_POLICY_STALE_SQL = (
    "SELECT COUNT(*) FROM retention_policies WHERE status = 'paused' AND updated_at < ?"
)


def ops12_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """API key and retention policy/ledger findings."""

    check = _make_check(conn, add)
    now = format_ts(moment)
    if _table_exists(conn, "api_keys"):
        check(
            "error",
            "api_key_incoherent",
            "api keys whose status, expiry, or usage evidence disagree",
            "SELECT COUNT(*) FROM api_keys WHERE "
            "(status = 'revoked') != (revoked_at != '') "
            "OR (status = 'active' AND (revoked_by != '' "
            "OR revoke_reason != '')) "
            "OR (expires_at != '' AND expires_at <= created_at) "
            "OR (last_used_at != '') != (usage_count > 0) "
            "OR (last_used_at != '' AND last_used_at < created_at) "
            "OR (last_used_at != '' AND expires_at != '' "
            "AND last_used_at >= expires_at) "
            "OR (revoked_at != '' AND revoked_at < created_at) "
            "OR (last_used_at != '' AND revoked_at != '' "
            "AND last_used_at > revoked_at) "
            "OR scopes = '' OR scopes LIKE '% %'",
        )
        check(
            "warning",
            "api_key_credential_not_restored",
            "active api keys restored from a snapshot whose "
            "credential was not carried; reissue them",
            RESTORED_KEY_SQL,
            (RESTORED_KEY_HASH_PREFIX + "%",),
        )
        check(
            "warning",
            "api_key_expired",
            "active api keys past their expiry",
            EXPIRED_KEY_SQL,
            (now,),
        )
        check(
            "warning",
            "api_key_expiring",
            "active api keys expiring within 30 days",
            EXPIRING_KEY_SQL,
            (now, format_ts(moment + timedelta(days=30))),
        )

    if _table_exists(conn, "retention_policies"):
        check(
            "error",
            "retention_incoherent",
            "retention policies or sweeps whose horizon and ledger disagree",
            "SELECT (SELECT COUNT(*) FROM retention_policies "
            "WHERE updated_at < created_at) "
            "+ (SELECT COUNT(*) FROM retention_sweeps s WHERE "
            "s.target = 'readings' "
            "OR (s.rows_deleted = 0) != (s.batches = 0) "
            "OR s.batches > s.rows_deleted "
            "OR s.rows_deleted > s.batches * 10000 "
            "OR s.cutoff_at != strftime('%Y-%m-%dT%H:%M:%SZ', "
            "s.swept_at, '-' || s.retain_days || ' days') "
            "OR NOT EXISTS (SELECT 1 FROM retention_policies p "
            "WHERE p.target = s.target "
            "AND s.swept_at >= p.created_at))",
        )
        check(
            "warning",
            "retention_policy_paused_stale",
            "retention policies paused for over 90 days",
            PAUSED_POLICY_STALE_SQL,
            (format_ts(moment - timedelta(days=90)),),
        )
