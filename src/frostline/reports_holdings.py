"""Holdings reports: chamber occupancy and inventory valuation.

Split from :mod:`frostline.reports`, which keeps the dashboard and
re-exports these so callers keep one entry point. A location with
``capacity_units = 0`` is uncapacitated; its units are reported
separately and never enter a utilization denominator.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.render import rows_to_dicts
from frostline.reports_common import _percent
from frostline.timeutil import now_ts

__all__ = [
    "inventory_valuation",
    "occupancy_by_chamber",
]


def occupancy_by_chamber(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Capacity and utilization per chamber, uncapacitated space apart."""
    rows = conn.execute(
        "SELECT c.code AS chamber_code, c.name AS chamber_name, c.kind, c.status, "
        "COUNT(DISTINCT l.id) AS locations, "
        "SUM(CASE WHEN l.capacity_units > 0 THEN 1 ELSE 0 END) AS capacitated_locations, "
        "SUM(CASE WHEN l.capacity_units = 0 THEN 1 ELSE 0 END) AS uncapacitated_locations, "
        "COALESCE(SUM(l.capacity_units), 0) AS capacity_units "
        "FROM chambers c LEFT JOIN locations l ON l.chamber_id = c.id "
        "GROUP BY c.id ORDER BY c.code"
    ).fetchall()
    usage = {
        str(row["chamber_code"]): row
        for row in conn.execute(
            "SELECT c.code AS chamber_code, "
            "COALESCE(SUM(CASE WHEN l.capacity_units > 0 THEN s.qty_units ELSE 0 END), 0) "
            "AS used_capacitated, "
            "COALESCE(SUM(CASE WHEN l.capacity_units = 0 THEN s.qty_units ELSE 0 END), 0) "
            "AS used_uncapacitated, "
            "COALESCE(SUM(s.reserved_units), 0) AS reserved_units "
            "FROM chambers c "
            "JOIN locations l ON l.chamber_id = c.id "
            "LEFT JOIN stock s ON s.location_id = l.id "
            "GROUP BY c.id"
        )
    }
    result: list[dict[str, Any]] = []
    for row in rows:
        entry = {key: row[key] for key in row.keys()}  # noqa: SIM118
        used_row = usage.get(str(row["chamber_code"]))
        used_cap = int(used_row["used_capacitated"]) if used_row is not None else 0
        entry["used_capacity_units"] = used_cap
        entry["used_uncapacitated_units"] = (
            int(used_row["used_uncapacitated"]) if used_row is not None else 0
        )
        entry["reserved_units"] = int(used_row["reserved_units"]) if used_row is not None else 0
        entry["free_capacity_units"] = int(row["capacity_units"]) - used_cap
        entry["utilization_percent"] = _percent(used_cap, int(row["capacity_units"]))
        result.append(entry)
    return result


def _valuation_group(
    conn: sqlite3.Connection, dimension_sql: str, alias: str
) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {dimension_sql} AS {alias}, "  # noqa: S608
        "COALESCE(SUM(s.qty_units), 0) AS units_on_hand, "
        "COALESCE(SUM(s.reserved_units), 0) AS units_reserved, "
        "COALESCE(SUM(s.qty_units * p.weight_grams), 0) AS weight_grams, "
        "COUNT(DISTINCT s.lot_id) AS lots, COUNT(DISTINCT p.id) AS products "
        "FROM stock s "
        "JOIN lots lo ON lo.id = s.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN locations l ON l.id = s.location_id "
        "JOIN chambers ch ON ch.id = l.chamber_id "
        "WHERE s.qty_units > 0 "
        f"GROUP BY {alias} ORDER BY units_on_hand DESC, {alias}"
    ).fetchall()
    result = rows_to_dicts(list(rows))
    for entry in result:
        entry["units_available"] = int(entry["units_on_hand"]) - int(entry["units_reserved"])
        entry["weight_kg"] = round(int(entry["weight_grams"]) / 1000.0, 3)
    return result


def inventory_valuation(conn: sqlite3.Connection) -> dict[str, Any]:
    """Units and weight held, grouped three ways.

    The schema carries no product prices, so this is a physical
    valuation proxy (units and kilograms), not a monetary one.
    """
    return {
        "generated_at": now_ts(),
        "by_customer": _valuation_group(conn, "c.code", "customer_code"),
        "by_temp_class": _valuation_group(conn, "p.temp_class", "temp_class"),
        "by_chamber": _valuation_group(conn, "ch.code", "chamber_code"),
    }
