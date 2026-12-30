"""Wave reports: progress, picks per location, and order aging.

Read-only views over the wave tables joined to orders and
allocations. Progress answers "where is each open wave", picks per
location answers "which slots will the picker visit, and how much
comes out of each", and aging answers "which orders have been
sitting in a wave too long". Ages are whole days from the moment the
order joined the wave, judged at an explicit ``as_of`` timestamp so
reports are reproducible.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.render import row_to_dict
from frostline.timeutil import normalize_ts, now_ts, parse_ts
from frostline.waves_common import _member_units, _wave_row, require_str
from frostline.waves_schema import require_waves_schema

__all__ = ["location_picks", "order_aging", "wave_progress"]


def wave_progress(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every open wave with member counts and unit progress."""
    require_waves_schema(conn)
    waves = conn.execute(
        "SELECT * FROM picking_waves WHERE status IN ('planned', 'released', 'picking') ORDER BY id"
    ).fetchall()
    entries: list[dict[str, Any]] = []
    for wave in waves:
        members = conn.execute(
            "SELECT wo.status, wo.order_id, o.reference, o.status AS order_status "
            "FROM wave_orders wo JOIN orders o ON o.id = wo.order_id "
            "WHERE wo.wave_id = ? AND wo.status != 'removed' ORDER BY wo.id",
            (wave["id"],),
        ).fetchall()
        ordered = picked = reserved = 0
        by_status: dict[str, int] = {}
        for member in members:
            units = _member_units(conn, int(member["order_id"]))
            ordered += units["qty_ordered"]
            picked += units["qty_picked"]
            reserved += units["qty_reserved"]
            by_status[str(member["status"])] = by_status.get(str(member["status"]), 0) + 1
        entries.append(
            {
                "wave": wave["number"],
                "status": wave["status"],
                "zone": wave["zone"],
                "chamber_code": wave["chamber_code"],
                "created_at": wave["created_at"],
                "released_at": wave["released_at"],
                "orders": len(members),
                "orders_by_status": by_status,
                "qty_ordered": ordered,
                "qty_reserved": reserved,
                "qty_picked": picked,
                "picked_pct": round(100.0 * picked / ordered, 1) if ordered else 0.0,
            }
        )
    return {"waves": entries, "open_waves": len(entries)}


def location_picks(conn: sqlite3.Connection, number: str | None = None) -> dict[str, Any]:
    """Reserved and picked units per location, one wave or all open.

    Reserved units are work still to walk to; picked units are work
    already taken from the slot by wave orders. Locations are in
    walk order so the report reads like the route.
    """
    require_waves_schema(conn)
    clauses = "wo.status IN ('reserved', 'picking', 'done')"
    params: list[object] = []
    scope = "open waves"
    if number is not None:
        wave = _wave_row(conn, number)
        clauses += " AND wo.wave_id = ?"
        params.append(wave["id"])
        scope = str(wave["number"])
    else:
        clauses += " AND w.status IN ('released', 'picking')"
    rows = conn.execute(
        "SELECT loc.code AS location_code, ch.code AS chamber_code, "  # noqa: S608
        "loc.aisle, loc.rack, loc.level, loc.position, "
        "COUNT(DISTINCT wo.order_id) AS orders, "
        "SUM(CASE WHEN a.status = 'reserved' THEN a.qty_units ELSE 0 END) "
        "AS reserved_units, "
        "SUM(CASE WHEN a.status = 'picked' THEN a.qty_units ELSE 0 END) "
        "AS picked_units, "
        "COUNT(a.id) AS allocation_lines "
        "FROM allocations a "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN wave_orders wo ON wo.order_id = ol.order_id "
        "JOIN picking_waves w ON w.id = wo.wave_id "
        "JOIN locations loc ON loc.id = a.location_id "
        "JOIN chambers ch ON ch.id = loc.chamber_id "
        f"WHERE {clauses} AND a.status IN ('reserved', 'picked') "
        "GROUP BY loc.id "
        "ORDER BY ch.code, loc.aisle, loc.rack, loc.level, loc.position, loc.code",
        params,
    ).fetchall()
    locations = [row_to_dict(row) for row in rows]
    return {
        "scope": scope,
        "locations": locations,
        "location_count": len(locations),
        "reserved_units": sum(int(loc["reserved_units"]) for loc in locations),
        "picked_units": sum(int(loc["picked_units"]) for loc in locations),
    }


def order_aging(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Orders waiting in open waves, bucketed by whole days in wave."""
    require_waves_schema(conn)
    moment = normalize_ts(require_str(as_of, field="as of"), field="as of") if as_of else now_ts()
    judged = parse_ts(moment)
    rows = conn.execute(
        "SELECT w.number AS wave, w.status AS wave_status, "
        "o.reference AS order_reference, o.status AS order_status, "
        "c.code AS customer_code, wo.status AS member_status, "
        "wo.added_at, wo.failure_reason "
        "FROM wave_orders wo "
        "JOIN picking_waves w ON w.id = wo.wave_id "
        "JOIN orders o ON o.id = wo.order_id "
        "JOIN customers c ON c.id = o.customer_id "
        "WHERE w.status IN ('planned', 'released', 'picking') "
        "AND wo.status IN ('pending', 'reserved', 'failed', 'picking') "
        "ORDER BY wo.added_at, wo.id"
    ).fetchall()
    buckets = {"under_1_day": 0, "days_1_3": 0, "days_4_7": 0, "over_7_days": 0}
    orders: list[dict[str, Any]] = []
    for row in rows:
        age_days = max(0, (judged - parse_ts(str(row["added_at"]))).days)
        if age_days < 1:
            buckets["under_1_day"] += 1
        elif age_days <= 3:
            buckets["days_1_3"] += 1
        elif age_days <= 7:
            buckets["days_4_7"] += 1
        else:
            buckets["over_7_days"] += 1
        entry = row_to_dict(row)
        entry["age_days"] = age_days
        orders.append(entry)
    return {"as_of": moment, "buckets": buckets, "orders": orders}
