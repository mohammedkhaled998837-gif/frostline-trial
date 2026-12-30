"""Cross-dock lookups, presentation, and reports.

Split from :mod:`frostline.crossdock` the same way yard reports are:
this module holds the list/get queries plus the read-only
board/dwell/throughput/exception reports, and the service module
imports the helpers from here. The shared constants, row lookups,
and dict presentation live in
:mod:`frostline.crossdock_report_lookups` and are re-exported here.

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

from frostline.crossdock_schema import require_crossdock_schema
from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import parse_ts, utcnow
from frostline.validation import require_choice, require_code, require_date


def list_lanes(conn: sqlite3.Connection, *, status: str | None = None) -> list[dict[str, Any]]:
    """All lanes in location-code order, optionally filtered by status."""
    require_crossdock_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("ln.status = ?")
        params.append(require_choice(status, LANE_STATUSES, field="status"))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(_LANE_SELECT + where + "ORDER BY loc.code", params).fetchall()
    return [lane_dict(conn, row) for row in rows]


def get_lane(conn: sqlite3.Connection, location_code: str) -> dict[str, Any]:
    """One lane with its current staging load."""
    require_crossdock_schema(conn)
    return lane_dict(conn, lane_row(conn, location_code))


def list_flows(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    lane_code: str | None = None,
    order_reference: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Flows newest first, optionally filtered."""
    require_crossdock_schema(conn)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValidationError("limit must be between 1 and 1000")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationError("offset must not be negative")
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("f.status = ?")
        params.append(require_choice(status, FLOW_STATUSES, field="status"))
    if lane_code is not None:
        clauses.append("loc.code = ?")
        params.append(require_code(lane_code, field="lane"))
    if order_reference is not None:
        clauses.append("UPPER(o.reference) = ?")
        params.append(require_code(order_reference, field="order reference"))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(
        _FLOW_SELECT + where + "ORDER BY f.id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [flow_dict(row) for row in rows]


def get_flow(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One flow with its allocation links."""
    require_crossdock_schema(conn)
    flow = flow_row(conn, number)
    result = flow_dict(flow)
    links = conn.execute(
        "SELECT fa.id, fa.allocation_id, fa.qty_units, fa.created_at, "
        "o.reference AS order_reference, a.status AS allocation_status, "
        "a.qty_units AS allocation_qty "
        "FROM crossdock_flow_allocations fa "
        "JOIN orders o ON o.id = fa.order_id "
        "JOIN allocations a ON a.id = fa.allocation_id "
        "WHERE fa.flow_id = ? ORDER BY fa.id",
        (int(flow["id"]),),
    ).fetchall()
    result["allocations"] = [row_to_dict(row) for row in links]
    return result


def _as_of(as_of: str | None) -> datetime:
    if as_of is not None and not isinstance(as_of, str):
        raise ValidationError("as_of must be an ISO timestamp")
    return parse_ts(as_of, field="as_of") if as_of is not None else utcnow()


def lane_board(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Per-lane staging load, oldest dwell, and SLA breaches."""
    require_crossdock_schema(conn)
    moment = _as_of(as_of)
    lanes: list[dict[str, Any]] = []
    total_breaching = 0
    for lane in list_lanes(conn):
        flows = conn.execute(
            _FLOW_SELECT + "WHERE f.lane_id = ? AND f.status IN ('planned', 'staged', 'exception')",
            (int(lane["id"]),),
        ).fetchall()
        dicts = [flow_dict(row, as_of=moment) for row in flows]
        dwells = [d["dwell_minutes"] for d in dicts if d["dwell_minutes"] is not None]
        breaching = [d for d in dicts if d["sla_breached"]]
        total_breaching += len(breaching)
        lane["oldest_dwell_minutes"] = max(dwells) if dwells else None
        lane["breaching_flows"] = len(breaching)
        lane["exception_flows"] = sum(1 for d in dicts if d["status"] == "exception")
        lanes.append(lane)
    return {
        "as_of": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lanes": lanes,
        "breaching_flows": total_breaching,
    }


def dwell_report(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Open flows holding units, breaching first then longest dwell."""
    require_crossdock_schema(conn)
    moment = _as_of(as_of)
    rows = conn.execute(
        _FLOW_SELECT + "WHERE f.status IN ('planned', 'staged', 'exception') "
        "AND f.staged_qty - f.dispatched_qty - f.diverted_qty > 0"
    ).fetchall()
    flows = [flow_dict(row, as_of=moment) for row in rows]
    flows.sort(key=lambda d: (not d["sla_breached"], -(d["dwell_minutes"] or 0), d["number"]))
    return {
        "as_of": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "flows": flows,
        "breaching_flows": sum(1 for d in flows if d["sla_breached"]),
    }


def exceptions_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Open exception flows grouped by kind."""
    require_crossdock_schema(conn)
    rows = conn.execute(_FLOW_SELECT + "WHERE f.status = 'exception' ORDER BY f.id").fetchall()
    flows = [flow_dict(row) for row in rows]
    by_kind = {
        kind: sum(1 for d in flows if d["exception_kind"] == kind) for kind in EXCEPTION_KINDS
    }
    return {"flows": flows, "by_kind": by_kind, "open_exceptions": len(flows)}


def throughput_report(conn: sqlite3.Connection, *, since: str, until: str) -> dict[str, Any]:
    """Units staged/dispatched/diverted and dwell SLA compliance.

    The window is inclusive dates judged on each flow's staging date
    for staged units and dispatch date for dispatched units, so a
    flow staged before the window but dispatched inside it still
    counts as throughput. Compliance is over flows dispatched in the
    window whose final dwell fits their lane SLA.
    """
    require_crossdock_schema(conn)
    start = require_date(since, field="since")
    end = require_date(until, field="until")
    if end < start:
        raise ValidationError("until must not be before since")
    rows = conn.execute(_FLOW_SELECT + "ORDER BY f.id").fetchall()
    staged_units = dispatched_units = diverted_units = damaged_units = 0
    dispatched_flows = compliant = 0
    dwell_total = 0
    exceptions = 0
    for row in rows:
        staged_day = str(row["staged_at"])[:10]
        dispatched_day = str(row["dispatched_at"])[:10]
        if staged_day and start.isoformat() <= staged_day <= end.isoformat():
            staged_units += int(row["staged_qty"])
            damaged_units += int(row["damaged_qty"])
            diverted_units += int(row["diverted_qty"])
            if row["exception_kind"]:
                exceptions += 1
        if dispatched_day and start.isoformat() <= dispatched_day <= end.isoformat():
            dispatched_units += int(row["dispatched_qty"])
            dispatched_flows += 1
            dwell = _dwell_minutes(row, utcnow()) or 0
            dwell_total += dwell
            if dwell <= int(row["dwell_sla_minutes"]):
                compliant += 1
    return {
        "since": start.isoformat(),
        "until": end.isoformat(),
        "staged_units": staged_units,
        "damaged_units": damaged_units,
        "dispatched_units": dispatched_units,
        "diverted_units": diverted_units,
        "dispatched_flows": dispatched_flows,
        "exception_flows": exceptions,
        "avg_dwell_minutes": dwell_total // dispatched_flows if dispatched_flows else None,
        "sla_compliance_bp": (compliant * 10000 // dispatched_flows if dispatched_flows else None),
    }


from frostline.crossdock_report_lookups import (  # noqa: E402
    _FLOW_SELECT,
    _LANE_SELECT,
    _dwell_minutes,
    flow_dict,
    lane_dict,
)
from frostline.crossdock_report_lookups import (  # noqa: E402
    DEFAULT_DWELL_SLA_MINUTES as DEFAULT_DWELL_SLA_MINUTES,  # noqa: PLC0414
)
from frostline.crossdock_report_lookups import EXCEPTION_KINDS as EXCEPTION_KINDS  # noqa: E402, PLC0414
from frostline.crossdock_report_lookups import FLOW_STATUSES as FLOW_STATUSES  # noqa: E402, PLC0414
from frostline.crossdock_report_lookups import LANE_STATUSES as LANE_STATUSES  # noqa: E402, PLC0414
from frostline.crossdock_report_lookups import OPEN_FLOW_STATUSES as OPEN_FLOW_STATUSES  # noqa: E402, PLC0414
from frostline.crossdock_report_lookups import flow_row as flow_row  # noqa: E402, PLC0414
from frostline.crossdock_report_lookups import lane_row as lane_row  # noqa: E402, PLC0414
