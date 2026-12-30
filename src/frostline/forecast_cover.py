"""FEFO stock-cover simulation for forecasting (split from forecast).

Usable stock mirrors allocation rules: available lots, unreserved
units, no quarantine or dock locations, active chambers, not yet
expired. The simulation consumes forecast demand earliest-expiry
first; units left in a lot the morning after its expiry date are
wasted, so short-dated stock cannot flatter the cover figure.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.forecast_models import _round2
from frostline.timeutil import format_date


def _usable_lots(conn: sqlite3.Connection, product_id: int, *, as_of: date) -> list[dict[str, Any]]:
    """FEFO-ordered usable stock: expiry date ('' = undated, last), units."""
    rows = conn.execute(
        "SELECT lots.expiry_date, "
        "SUM(stock.qty_units - stock.reserved_units) AS units "
        "FROM stock "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN locations ON locations.id = stock.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "WHERE lots.product_id = ? AND lots.status = 'available' "
        "AND locations.kind NOT IN ('quarantine', 'dock') "
        "AND locations.status = 'active' AND chambers.status = 'active' "
        "AND (lots.expiry_date = '' OR lots.expiry_date >= ?) "
        "GROUP BY lots.expiry_date",
        (product_id, format_date(as_of)),
    ).fetchall()
    lots = [
        {"expiry_date": str(row["expiry_date"]), "units": float(row["units"] or 0)}
        for row in rows
        if int(row["units"] or 0) > 0
    ]
    lots.sort(key=lambda lot: (lot["expiry_date"] == "", lot["expiry_date"]))
    return lots


def _simulate_cover(
    lots: list[dict[str, Any]],
    forecast: list[dict[str, Any]],
    *,
    as_of: date,
) -> dict[str, Any]:
    """Consume forecast FEFO; report cover, stock-out day, usable units.

    ``forecast`` may be longer than the display horizon; simulation
    stops at the first day demand cannot be met in full.
    """
    remaining = [dict(lot) for lot in lots]
    available = sum(lot["units"] for lot in remaining)
    consumed = 0.0
    wasted = 0.0
    cover_days = 0
    stockout_date: str | None = None
    for index, day in enumerate(forecast):
        today = as_of + timedelta(days=index + 1)
        # Units left in a lot the morning after expiry are wasted.
        for lot in remaining:
            if lot["expiry_date"] and lot["expiry_date"] < format_date(today):
                wasted += lot["units"]
                lot["units"] = 0.0
        demand = float(day["units"])
        if demand <= 0:
            cover_days += 1
            continue
        left = demand
        for lot in remaining:
            take = min(lot["units"], left)
            lot["units"] -= take
            left -= take
            if left <= 0:
                break
        consumed += demand - left
        if left > 0:
            stockout_date = format_date(today)
            break
        cover_days += 1
    return {
        "available_units": int(available),
        "consumed_units": _round2(consumed),
        "expiry_adjusted_units": _round2(available - wasted),
        "wasted_units": _round2(wasted),
        "days_of_cover": cover_days,
        "stockout_date": stockout_date,
    }


def _risk(days_of_cover: int, has_demand: bool) -> str:
    if not has_demand:
        return "none"
    if days_of_cover <= 7:
        return "high"
    if days_of_cover <= 14:
        return "medium"
    return "low"
