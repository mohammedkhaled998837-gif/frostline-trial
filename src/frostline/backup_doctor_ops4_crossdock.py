"""Cross-dock findings for ``doctor``.

Split out of :mod:`frostline.backup_doctor_ops4` at the cross-dock
seam, alongside the mapping and purchasing findings that stay
there: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (flow counters that promise more than was
staged); warnings mean operations need attention (cross-dock
dwell past its lane SLA).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
CROSSDOCK_DWELL_BREACH_SQL = (
    "SELECT COUNT(*) FROM crossdock_flows f "
    "JOIN crossdock_lanes ln ON ln.id = f.lane_id "
    "WHERE f.status IN ('planned', 'staged', 'exception') "
    "AND f.staged_qty - f.dispatched_qty - f.diverted_qty > 0 "
    "AND f.staged_at != '' "
    "AND (julianday(?) - julianday(f.staged_at)) * 1440 "
    "> ln.dwell_sla_minutes"
)


def _crossdock_findings(
    conn: sqlite3.Connection, check: Any, *, now: str, moment: datetime
) -> None:
    """Cross-dock findings."""
    if _table_exists(conn, "crossdock_flows"):
        check(
            "error",
            "crossdock_flow_incoherent",
            "cross-dock flows whose counters, stamps, exception, lane, "
            "or open-flow uniqueness disagree",
            "SELECT (SELECT COUNT(*) FROM crossdock_flows f "
            "JOIN crossdock_lanes ln ON ln.id = f.lane_id "
            "JOIN locations loc ON loc.id = ln.location_id WHERE "
            "loc.kind != 'dock' "
            "OR f.staged_qty + f.damaged_qty > f.expected_qty "
            "OR f.allocated_qty > f.staged_qty "
            "OR f.dispatched_qty > f.allocated_qty "
            "OR f.diverted_qty > f.staged_qty - f.allocated_qty "
            "OR (f.staged_qty > 0 AND f.lot_id IS NULL) "
            "OR (f.status = 'exception' AND f.exception_kind = '') "
            "OR (f.status IN ('planned', 'staged') AND f.exception_kind != '') "
            "OR (f.status IN ('planned', 'cancelled') AND "
            "(f.staged_qty > 0 OR f.allocated_qty > 0 "
            "OR f.dispatched_qty > 0 OR f.diverted_qty > 0)) "
            "OR (f.status = 'dispatched' AND (f.dispatched_qty = 0 "
            "OR f.dispatched_qty + f.diverted_qty < f.staged_qty)) "
            "OR (f.status = 'diverted' AND (f.dispatched_qty > 0 "
            "OR f.staged_qty = 0 OR f.diverted_qty < f.staged_qty)) "
            "OR (f.staged_at != '') != (f.staged_qty > 0) "
            "OR (f.dispatched_at != '') != (f.dispatched_qty > 0) "
            "OR (f.status IN ('dispatched', 'diverted', 'cancelled')) "
            "!= (f.closed_at != '')) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM crossdock_flows "
            "WHERE status IN ('planned', 'staged', 'exception') "
            "GROUP BY receipt_line_id HAVING COUNT(*) > 1))",
        )
        check(
            "error",
            "crossdock_allocation_mismatch",
            "cross-dock flows whose allocation links disagree with their allocated counter",
            "SELECT COUNT(*) FROM crossdock_flows f WHERE "
            "f.allocated_qty != (SELECT COALESCE(SUM(qty_units), 0) "
            "FROM crossdock_flow_allocations WHERE flow_id = f.id)",
        )
        check(
            "error",
            "crossdock_lane_holding_out_of_service",
            "cross-dock lanes out of service while still holding staged units",
            "SELECT COUNT(*) FROM crossdock_lanes ln "
            "WHERE ln.status != 'active' AND EXISTS "
            "(SELECT 1 FROM crossdock_flows f WHERE f.lane_id = ln.id "
            "AND f.status IN ('planned', 'staged', 'exception') "
            "AND f.staged_qty - f.dispatched_qty - f.diverted_qty > 0)",
        )
        check(
            "warning",
            "crossdock_dwell_breach",
            "cross-dock flows dwelling past their lane SLA",
            CROSSDOCK_DWELL_BREACH_SQL,
            (now,),
        )
        stale = format_ts(moment - timedelta(days=1))
        check(
            "warning",
            "crossdock_exception_stale",
            "cross-dock flows on exception hold for over a day",
            "SELECT COUNT(*) FROM crossdock_flows WHERE status = 'exception' AND planned_at < ?",
            (stale,),
        )
