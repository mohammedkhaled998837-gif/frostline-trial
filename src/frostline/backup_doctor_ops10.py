"""Operations findings for ``doctor`` (webhooks).

Split out of :mod:`frostline.backup_doctor_ops9` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a delivery whose budget counter, stamps, or
status disagree with its attempt log, a secret fingerprint that
does not match its hash); warnings mean operations need
attention (subscriptions restored from a snapshot whose signing
secret was not carried and must be rotated before resuming,
deliveries that exhausted their attempt budget, pending
deliveries long past due).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _findings_context, _table_exists
from frostline.interchange_import_webhooks import restored_secret_hash
from frostline.timeutil import format_ts
from frostline.webhooks_common import MAX_ATTEMPTS

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
FAILED_DELIVERY_SQL = "SELECT COUNT(*) FROM webhook_deliveries WHERE status = 'failed'"
STALE_PENDING_SQL = (
    "SELECT COUNT(*) FROM webhook_deliveries d "
    "JOIN webhook_subscriptions s ON s.id = d.subscription_id "
    "WHERE d.status = 'pending' AND s.status = 'active' AND ("
    "(d.next_attempt_at != '' AND d.next_attempt_at < ?) "
    "OR (d.next_attempt_at = '' AND d.created_at < ?))"
)


def not_restored_count(conn: sqlite3.Connection) -> int:
    """Subscriptions still carrying the snapshot secret marker.

    The marker is derived from public metadata, so recognising
    it is a recomputation per row rather than a SQL pattern.
    """
    return sum(
        1
        for row in conn.execute(
            "SELECT name, secret_prefix, secret_hash, created_at FROM webhook_subscriptions"
        )
        if str(row[2]) == restored_secret_hash(str(row[0]), str(row[1]), str(row[3]))
    )


def _fingerprint_mismatches(conn: sqlite3.Connection) -> int:
    """Real secrets whose fingerprint does not match their hash.

    Restored subscriptions are exempt: their fingerprint names
    the original secret while the hash is the unusable marker.
    """
    return sum(
        1
        for row in conn.execute(
            "SELECT name, secret_prefix, secret_hash, created_at FROM webhook_subscriptions"
        )
        if str(row[2]) != restored_secret_hash(str(row[0]), str(row[1]), str(row[3]))
        and str(row[1]) != str(row[2])[:12]
    )


def ops10_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Webhook subscription and delivery findings."""

    check, _now, _today = _findings_context(conn, add, moment)
    if not _table_exists(conn, "webhook_subscriptions"):
        return
    incoherent = _count(
        conn,
        "SELECT (SELECT COUNT(*) FROM webhook_subscriptions "
        "WHERE event_prefixes = '' OR length(secret_hash) != 64) "
        "+ (SELECT COUNT(*) FROM webhook_deliveries d WHERE "
        "d.attempt_count > ? "
        "OR (d.status = 'failed' AND d.attempt_count != ?) "
        "OR (d.status = 'pending' AND d.attempt_count >= ?) "
        "OR (d.status = 'delivered') != (d.delivered_at != '') "
        "OR (d.status != 'pending' AND d.next_attempt_at != '') "
        "OR d.attempt_count > (SELECT COUNT(*) "
        "FROM webhook_delivery_attempts a WHERE a.delivery_id = d.id) "
        "OR d.last_attempt_at != COALESCE((SELECT MAX(a.attempted_at) "
        "FROM webhook_delivery_attempts a WHERE a.delivery_id = d.id), '') "
        "OR (d.status = 'delivered' AND NOT EXISTS "
        "(SELECT 1 FROM webhook_delivery_attempts a "
        "WHERE a.delivery_id = d.id AND a.outcome = 'delivered' "
        "AND a.attempted_at = d.delivered_at)) "
        "OR (d.status != 'delivered' AND EXISTS "
        "(SELECT 1 FROM webhook_delivery_attempts a "
        "WHERE a.delivery_id = d.id AND a.outcome = 'delivered'))) "
        "+ (SELECT COUNT(*) FROM webhook_delivery_attempts a WHERE "
        "(a.outcome = 'delivered' AND (a.error != '' "
        "OR a.status_code IS NULL "
        "OR a.status_code < 200 OR a.status_code >= 300)) "
        "OR (a.outcome = 'failed' AND a.status_code >= 200 "
        "AND a.status_code < 300) "
        "OR a.attempt_no > (SELECT COUNT(*) "
        "FROM webhook_delivery_attempts b "
        "WHERE b.delivery_id = a.delivery_id))",
        (MAX_ATTEMPTS, MAX_ATTEMPTS, MAX_ATTEMPTS),
    )
    add(
        "error",
        "webhook_incoherent",
        "webhook subscriptions, deliveries, or attempts that disagree",
        incoherent + _fingerprint_mismatches(conn),
    )
    add(
        "warning",
        "webhook_secret_not_restored",
        "webhook subscriptions restored from a snapshot whose "
        "signing secret was not carried; rotate the secret, then resume",
        not_restored_count(conn),
    )
    check(
        "warning",
        "webhook_delivery_failed",
        "webhook deliveries that exhausted their attempt budget",
        FAILED_DELIVERY_SQL,
    )
    stale_before = format_ts(moment - timedelta(days=1))
    check(
        "warning",
        "webhook_delivery_stale_pending",
        "pending webhook deliveries more than a day past due",
        STALE_PENDING_SQL,
        (stale_before, stale_before),
    )
