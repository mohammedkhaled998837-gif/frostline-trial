"""Transport findings for ``doctor``.

Split out of :mod:`frostline.backup_doctor_ops5` at the transport
seam, alongside the incident and onboarding findings that stay
there: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a completed route with stops still open);
warnings mean operations need attention (routes still out a day
after departure, temperature checks outside the route band).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what overdue means.
TRANSPORT_ROUTE_STALE_SQL = (
    "SELECT COUNT(*) FROM transport_routes WHERE status = 'in_progress' AND departed_at < ?"
)


def _transport_findings(conn: sqlite3.Connection, check: Any, *, moment: datetime) -> None:
    """Transport findings."""
    if _table_exists(conn, "transport_routes"):
        check(
            "error",
            "transport_route_incoherent",
            "transport routes whose status, stamps, band, or stop settlement disagree",
            "SELECT COUNT(*) FROM transport_routes r WHERE "
            "(r.status = 'planned' AND (r.departed_at != '' "
            "OR r.completed_at != '' OR r.cancelled_at != '')) "
            "OR (r.status = 'in_progress' AND (r.departed_at = '' "
            "OR r.completed_at != '' OR r.cancelled_at != '')) "
            "OR (r.status = 'completed' AND (r.departed_at = '' "
            "OR r.completed_at = '' OR r.cancelled_at != '' "
            "OR r.completed_at < r.departed_at)) "
            "OR (r.status = 'cancelled' AND (r.cancelled_at = '' "
            "OR r.completed_at != '')) "
            "OR (r.status != 'cancelled' AND r.cancel_reason != '') "
            "OR (r.temp_min_milli IS NOT NULL "
            "AND r.temp_max_milli IS NOT NULL "
            "AND r.temp_min_milli > r.temp_max_milli) "
            "OR (r.status IN ('in_progress', 'completed') AND NOT EXISTS ("
            "SELECT 1 FROM transport_stops s WHERE s.route_id = r.id)) "
            "OR (r.status = 'completed' AND EXISTS ("
            "SELECT 1 FROM transport_stops s WHERE s.route_id = r.id "
            "AND s.status IN ('pending', 'arrived')))",
        )
        check(
            "error",
            "transport_stop_incoherent",
            "transport stops whose status, stamps, quantities, "
            "signature, exception, or open-route uniqueness disagree",
            "SELECT (SELECT COUNT(*) FROM transport_stops s "
            "JOIN transport_routes r ON r.id = s.route_id WHERE "
            "(s.status = 'pending' AND (s.arrived_at != '' "
            "OR s.departed_at != '' OR s.received_qty IS NOT NULL "
            "OR s.signature_name != '' OR s.exception_kind != '')) "
            "OR (s.status = 'arrived' AND (s.arrived_at = '' "
            "OR s.departed_at != '' OR s.received_qty IS NOT NULL "
            "OR s.signature_name != '' OR s.exception_kind != '')) "
            "OR (s.status IN ('delivered', 'failed') AND "
            "(s.arrived_at = '' OR s.departed_at = '' "
            "OR s.departed_at < s.arrived_at)) "
            "OR (s.status = 'delivered' AND (s.received_qty IS NULL "
            "OR s.received_qty <= 0 "
            "OR s.received_qty > s.expected_qty "
            "OR s.signature_name = '' "
            "OR (s.received_qty < s.expected_qty "
            "AND s.exception_kind = ''))) "
            "OR (s.status = 'failed' AND (s.received_qty IS NULL "
            "OR s.received_qty != 0 OR s.exception_kind = '')) "
            "OR (r.departed_at != '' AND s.arrived_at != '' "
            "AND s.arrived_at < r.departed_at)) "
            "+ (SELECT COALESCE(SUM(n - 1), 0) FROM ("
            "SELECT COUNT(*) AS n FROM transport_stops s "
            "JOIN transport_routes r ON r.id = s.route_id "
            "WHERE r.status IN ('planned', 'in_progress') "
            "GROUP BY s.order_id HAVING COUNT(*) > 1))",
        )
        check(
            "error",
            "transport_temp_check_incoherent",
            "route temperature checks predating departure",
            "SELECT COUNT(*) FROM transport_temp_checks k "
            "JOIN transport_routes r ON r.id = k.route_id "
            "WHERE r.departed_at != '' AND k.checked_at < r.departed_at",
        )
        stale = format_ts(moment - timedelta(days=1))
        check(
            "warning",
            "transport_route_stale",
            "routes still in progress a day after departure",
            TRANSPORT_ROUTE_STALE_SQL,
            (stale,),
        )
        check(
            "warning",
            "transport_temp_excursion",
            "route temperature checks outside the route band",
            "SELECT COUNT(*) FROM transport_temp_checks k "
            "JOIN transport_routes r ON r.id = k.route_id "
            "WHERE (r.temp_min_milli IS NOT NULL "
            "AND k.temp_milli < r.temp_min_milli) "
            "OR (r.temp_max_milli IS NOT NULL "
            "AND k.temp_milli > r.temp_max_milli)",
        )
