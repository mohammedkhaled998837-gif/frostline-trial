"""Shared constants and source queries for warehouse planning.

Split from :mod:`frostline.planning`: the effective-date helper,
pick rates, and FEFO reserve sources that replenishment and the
other planning modules consult. Which chamber kinds may hold a
product is not decided here: planning reads each product's
operator-stated ``allowed_chamber_kinds`` (see
:mod:`frostline.planning_capacity`), so there is no second
temperature-class table to drift from the stated choice.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from frostline.timeutil import format_date, parse_date, today_utc

# Dock and quarantine slots are transit/isolation and never
# slotting targets; reserve stock lives in pallet/bulk locations.
SOURCE_KINDS = ("pallet", "bulk")


def _as_of_date(value: str | date | None) -> date:
    if value is None:
        return today_utc()
    if isinstance(value, date):
        return value
    return parse_date(value, field="as of")


def _pick_rates(conn: sqlite3.Connection, *, as_of: date, window_days: int) -> dict[int, float]:
    """Units picked per day per product over the trailing window.

    Pick movements carry a negative signed quantity at the pick
    location, so the rate is the absolute picked total divided by the
    window length. Products with no picks are absent (rate zero).
    """
    start = format_date(as_of - timedelta(days=window_days - 1))
    end = format_date(as_of)
    rows = conn.execute(
        "SELECT lots.product_id AS product_id, SUM(-movements.qty_units) AS picked "
        "FROM movements JOIN lots ON lots.id = movements.lot_id "
        "WHERE movements.kind = 'pick' AND movements.qty_units < 0 "
        "AND substr(movements.created_at, 1, 10) BETWEEN ? AND ? "
        "GROUP BY lots.product_id",
        (start, end),
    ).fetchall()
    return {int(row["product_id"]): int(row["picked"]) / window_days for row in rows}


def _reserve_sources(
    conn: sqlite3.Connection, *, product_id: int, as_of: date
) -> list[sqlite3.Row]:
    """Available reserve stock for a product, FEFO-first.

    Only unreserved units of available, unexpired lots in active
    pallet/bulk locations count: a replenishment suggestion must never
    promise units already allocated to an order or past their date.
    Undated lots sort last, matching the FEFO planner.
    """
    return list(
        conn.execute(
            "SELECT stock.lot_id, stock.location_id, "
            "stock.qty_units - stock.reserved_units AS available, "
            "lots.lot_code, lots.expiry_date, locations.code AS location_code, "
            "locations.chamber_id, chambers.code AS chamber_code "
            "FROM stock "
            "JOIN lots ON lots.id = stock.lot_id "
            "JOIN locations ON locations.id = stock.location_id "
            "JOIN chambers ON chambers.id = locations.chamber_id "
            "WHERE lots.product_id = ? AND lots.status = 'available' "
            "AND (lots.expiry_date = '' OR lots.expiry_date >= ?) "
            "AND locations.kind IN ('pallet', 'bulk') AND locations.status = 'active' "
            "AND chambers.status = 'active' "
            "AND stock.qty_units > stock.reserved_units "
            "ORDER BY (lots.expiry_date = ''), lots.expiry_date, lots.received_at, "
            "lots.id, locations.code",
            (product_id, format_date(as_of)),
        )
    )
