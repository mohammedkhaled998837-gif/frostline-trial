"""Pick-velocity classes and location distance for slotting.

Split from :mod:`frostline.planning_slotting` at the velocity seam;
the names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.inventory_common import PRODUCT_MOVEMENT_FROM_SQL, PRODUCT_ON_HAND_SQL
from frostline.timeutil import format_date


def _label_number(label: str, *, fallback: int) -> int:
    """Numeric value of an aisle/rack/level label.

    Plain numbers are used as-is (``"12"`` -> 12, ``"01"`` -> 1).
    Letter aisles map alphabetically (A=1, B=2, ..., Z=26, AA=27).
    Anything else falls back to its first embedded number, and labels
    with no usable value get ``fallback`` so they sort as far away
    rather than pretending to be prime space.
    """
    text = label.strip().upper()
    if not text:
        return fallback
    if text.isdigit():
        return int(text)
    if text.isalpha():
        value = 0
        for char in text:
            value = value * 26 + (ord(char) - ord("A") + 1)
        return value
    match = re.search(r"\d+", text)
    return int(match.group()) if match else fallback


def location_distance(aisle: str, rack: str, level: str) -> int:
    """Rough travel distance score for a location; lower is closer.

    Aisle dominates (each aisle step crosses the warehouse), then
    level (vertical travel on a forklift is slow), then rack depth.
    Unparseable labels score as distant, never as prime.
    """
    aisle_no = _label_number(aisle, fallback=99)
    rack_no = _label_number(rack, fallback=99)
    level_no = _label_number(level, fallback=9)
    return aisle_no * 100 + level_no * 10 + rack_no


def _velocity_classes(
    conn: sqlite3.Connection, *, as_of: date, window_days: int
) -> list[dict[str, Any]]:
    """Every stocked or picked product with its A/B/C velocity class.

    Classes follow the classic Pareto split on picked units in the
    window: A products account for the first 80% of picks, B the next
    15%, C the remainder including products never picked.
    """
    start = format_date(as_of - timedelta(days=window_days - 1))
    rows = conn.execute(
        "SELECT products.id AS product_id, products.sku, products.name, "
        "products.temp_class, customers.code AS customer_code, "
        "COALESCE(SUM(CASE WHEN movements.kind = 'pick' AND movements.qty_units < 0 "
        "AND substr(movements.created_at, 1, 10) BETWEEN ? AND ? "
        "THEN -movements.qty_units ELSE 0 END), 0) AS picked_units, "
        + PRODUCT_ON_HAND_SQL
        + PRODUCT_MOVEMENT_FROM_SQL
        + "HAVING picked_units > 0 OR on_hand_units > 0 "
        "ORDER BY picked_units DESC, products.sku",
        (start, format_date(as_of)),
    ).fetchall()
    total_picked = sum(int(row["picked_units"]) for row in rows)
    products: list[dict[str, Any]] = []
    cumulative = 0
    for row in rows:
        picked = int(row["picked_units"])
        if total_picked == 0 or picked == 0:
            velocity = "C"
        elif cumulative < total_picked * 0.80:
            velocity = "A"
        elif cumulative < total_picked * 0.95:
            velocity = "B"
        else:
            velocity = "C"
        cumulative += picked
        products.append(
            {
                "product_id": int(row["product_id"]),
                "customer_code": row["customer_code"],
                "sku": row["sku"],
                "name": row["name"],
                "temp_class": row["temp_class"],
                "picked_units": picked,
                "pick_share_percent": (
                    round(100 * picked / total_picked, 2) if total_picked else 0.0
                ),
                "on_hand_units": int(row["on_hand_units"]),
                "velocity_class": velocity,
            }
        )
    return products
