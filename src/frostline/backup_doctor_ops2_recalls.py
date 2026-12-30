"""Recall findings for ``doctor``.

Split out of :mod:`frostline.backup_doctor_ops2` at the recall
seam, alongside the claims and picking wave findings that stay
there: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the recovery
data itself is inconsistent (a closed recall with units still
outstanding, a recovery ledger that disagrees with its
counters); warnings mean operations need attention (blocked
recall lots, customers never notified).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health verdict
# can never disagree about what a stale recall means.
RECALL_STALE_DAYS = 7


def _recall_findings(conn: sqlite3.Connection, check: Any, *, moment: datetime) -> None:
    """Recall findings."""
    if _table_exists(conn, "recalls"):
        stale = format_ts(moment - timedelta(days=RECALL_STALE_DAYS))
        check(
            "error",
            "recall_closed_outstanding",
            "closed recalls with shipped units still unaccounted for",
            "SELECT COUNT(DISTINCT r.id) FROM recalls r "
            "JOIN recall_exposures e ON e.recall_id = r.id "
            "WHERE r.status = 'closed' AND e.shipped_units > "
            "e.returned_units + e.destroyed_units + e.written_off_units",
        )
        check(
            "error",
            "recall_contained_blocked_lots",
            "contained or closed recalls with pending or blocked lots",
            "SELECT COUNT(DISTINCT r.id) FROM recalls r "
            "JOIN recall_lots rl ON rl.recall_id = r.id "
            "WHERE r.status IN ('contained', 'closed') "
            "AND rl.containment IN ('pending', 'blocked')",
        )
        check(
            "error",
            "recall_cancelled_with_history",
            "cancelled recalls that quarantined lots or recorded recoveries",
            "SELECT COUNT(*) FROM recalls r WHERE r.status = 'cancelled' "
            "AND (EXISTS (SELECT 1 FROM recall_lots rl "
            "WHERE rl.recall_id = r.id AND rl.containment = 'quarantined') "
            "OR EXISTS (SELECT 1 FROM recall_recoveries rec "
            "WHERE rec.recall_id = r.id))",
        )
        check(
            "error",
            "recall_recovery_ledger_mismatch",
            "exposures whose recovery ledger disagrees with the counters",
            "SELECT COUNT(*) FROM recall_exposures e WHERE "
            "e.returned_units != COALESCE((SELECT SUM(rec.qty_units) "
            "FROM recall_recoveries rec WHERE rec.exposure_id = e.id "
            "AND rec.kind = 'returned'), 0) "
            "OR e.destroyed_units != COALESCE((SELECT SUM(rec.qty_units) "
            "FROM recall_recoveries rec WHERE rec.exposure_id = e.id "
            "AND rec.kind = 'destroyed'), 0) "
            "OR e.written_off_units != COALESCE((SELECT SUM(rec.qty_units) "
            "FROM recall_recoveries rec WHERE rec.exposure_id = e.id "
            "AND rec.kind = 'written_off'), 0)",
        )
        check(
            "warning",
            "recall_open_stale",
            "recalls open for over 7 days without containment",
            "SELECT COUNT(*) FROM recalls WHERE status = 'open' AND opened_at < ?",
            (stale,),
        )
        check(
            "warning",
            "recall_lot_blocked",
            "affected lots whose quarantine is blocked",
            "SELECT COUNT(*) FROM recall_lots WHERE containment = 'blocked'",
        )
        check(
            "warning",
            "recall_exposure_unnotified",
            "customer exposures on open recalls never marked notified",
            "SELECT COUNT(*) FROM recall_exposures e "
            "JOIN recalls r ON r.id = e.recall_id "
            "WHERE r.status IN ('open', 'contained') "
            "AND e.notified_at = ''",
        )
        check(
            "warning",
            "recall_outstanding_stale",
            "contained recalls with units outstanding for over 7 days",
            "SELECT COUNT(DISTINCT r.id) FROM recalls r "
            "JOIN recall_exposures e ON e.recall_id = r.id "
            "WHERE r.status = 'contained' AND r.contained_at < ? "
            "AND e.shipped_units > e.returned_units "
            "+ e.destroyed_units + e.written_off_units",
            (stale,),
        )
