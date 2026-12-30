"""Cross-dock shared constants, row lookups, and presentation.

Split from :mod:`frostline.crossdock_reports` (which owns the
list/get queries and the read-only reports and re-exports these)
so each module stays reviewable.

Dwell is measured from the first staging timestamp. A flow still
holding units in its lane breaches when its dwell passes the lane's
SLA; a dispatched flow is judged on its final staged-to-dispatched
dwell. Both are reported in whole minutes, floored, with compliance
in exact basis points (``None`` when nothing has dispatched yet, so
an empty lane never reads as perfect).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.timeutil import parse_ts, utcnow
from frostline.validation import require_code

LANE_STATUSES = ("active", "maintenance", "retired")
FLOW_STATUSES = ("planned", "staged", "exception", "dispatched", "diverted", "cancelled")
OPEN_FLOW_STATUSES = ("planned", "staged", "exception")
EXCEPTION_KINDS = ("short", "damaged", "other")
DEFAULT_DWELL_SLA_MINUTES = 240

_LANE_SELECT = (
    "SELECT ln.*, loc.code AS location_code, loc.kind AS location_kind, "
    "loc.capacity_units, loc.status AS location_status, "
    "ch.code AS chamber_code, ch.kind AS chamber_kind "
    "FROM crossdock_lanes ln "
    "JOIN locations loc ON loc.id = ln.location_id "
    "JOIN chambers ch ON ch.id = loc.chamber_id "
)
_FLOW_SELECT = (
    "SELECT f.*, loc.code AS lane_code, ln.dwell_sla_minutes, "
    "r.reference AS receipt_reference, r.status AS receipt_status, "
    "r.customer_id, c.code AS customer_code, p.sku, "
    "rl.lot_code AS planned_lot_code, l.lot_code, "
    "o.reference AS order_reference "
    "FROM crossdock_flows f "
    "JOIN crossdock_lanes ln ON ln.id = f.lane_id "
    "JOIN locations loc ON loc.id = ln.location_id "
    "JOIN receipts r ON r.id = f.receipt_id "
    "JOIN customers c ON c.id = r.customer_id "
    "JOIN products p ON p.id = f.product_id "
    "JOIN receipt_lines rl ON rl.id = f.receipt_line_id "
    "LEFT JOIN lots l ON l.id = f.lot_id "
    "LEFT JOIN orders o ON o.id = f.order_id "
)


def lane_row(conn: sqlite3.Connection, location_code: str) -> sqlite3.Row:
    """Fetch a lane by its location code or raise NotFoundError."""
    code = require_code(location_code, field="lane")
    row: sqlite3.Row | None = conn.execute(_LANE_SELECT + "WHERE loc.code = ?", (code,)).fetchone()
    if row is None:
        raise NotFoundError("cross-dock lane", code)
    return row


def flow_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """Fetch a flow by number (any case) or raise NotFoundError."""
    normalized = require_code(number, field="flow number")
    row: sqlite3.Row | None = conn.execute(
        _FLOW_SELECT + "WHERE UPPER(f.number) = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("cross-dock flow", normalized)
    return row


def _dwell_minutes(flow: sqlite3.Row, as_of: datetime, *, open_ended: bool = False) -> int | None:
    if not flow["staged_at"]:
        return None
    start = parse_ts(str(flow["staged_at"]), field="staged_at")
    remaining = int(flow["staged_qty"]) - int(flow["dispatched_qty"]) - int(flow["diverted_qty"])
    # A partial dispatch must not freeze the clock for the units
    # still in the lane; only a flow that has emptied is judged on
    # its final dispatch time.
    if flow["dispatched_at"] and not (open_ended and remaining > 0):
        end = parse_ts(str(flow["dispatched_at"]), field="dispatched_at")
    else:
        end = as_of
    return max(0, int((end - start).total_seconds()) // 60)


def flow_dict(flow: sqlite3.Row, *, as_of: datetime | None = None) -> dict[str, Any]:
    """A flow row with derived quantities and dwell judgement."""
    result = row_to_dict(flow)
    staged = int(flow["staged_qty"])
    allocated = int(flow["allocated_qty"])
    dispatched = int(flow["dispatched_qty"])
    diverted = int(flow["diverted_qty"])
    result["available_to_allocate"] = staged - allocated - diverted
    result["reserved_not_dispatched"] = allocated - dispatched
    result["remaining_in_lane"] = staged - dispatched - diverted
    result["short_qty"] = max(int(flow["expected_qty"]) - staged - int(flow["damaged_qty"]), 0)
    dwell = _dwell_minutes(flow, as_of or utcnow(), open_ended=True)
    result["dwell_minutes"] = dwell
    result["sla_breached"] = (
        dwell is not None
        and result["remaining_in_lane"] > 0
        and dwell > int(flow["dwell_sla_minutes"])
    )
    return result


def lane_dict(conn: sqlite3.Connection, lane: sqlite3.Row) -> dict[str, Any]:
    """A lane row with its current staging load."""
    result = row_to_dict(lane)
    load = conn.execute(
        "SELECT COUNT(*) AS open_flows, "
        "COALESCE(SUM(staged_qty - dispatched_qty - diverted_qty), 0) AS staged_units "
        "FROM crossdock_flows WHERE lane_id = ? "
        "AND status IN ('planned', 'staged', 'exception')",
        (int(lane["id"]),),
    ).fetchone()
    result["open_flows"] = int(load["open_flows"])
    result["staged_units"] = int(load["staged_units"])
    capacity = int(lane["capacity_units"])
    result["utilization_bp"] = result["staged_units"] * 10000 // capacity if capacity > 0 else None
    return result
