"""Slotting analysis: pick-velocity classes and relocation targets.

Split from :mod:`frostline.planning`; read-only like the rest of the
planning package. Fast movers stored far from the dock and slow
movers occupying prime aisles are flagged with concrete relocation
targets where space exists.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.planning import _as_of_date
from frostline.timeutil import format_date
from frostline.validation import require_positive_int


def _relocation_target(
    conn: sqlite3.Connection,
    *,
    chamber_id: int,
    qty: int,
    prime: bool,
    prime_aisles: int,
    exclude_location_id: int,
) -> dict[str, Any] | None:
    """Best shelf/pallet slot in a chamber on the wanted side of prime.

    Rated locations must have free capacity for the units;
    uncapacitated locations always qualify but rank after rated ones
    so planned space is used before overflow space.
    """
    rows = conn.execute(
        "SELECT locations.*, COALESCE(SUM(stock.qty_units), 0) AS occupancy "
        "FROM locations LEFT JOIN stock ON stock.location_id = locations.id "
        "WHERE locations.chamber_id = ? AND locations.status = 'active' "
        "AND locations.kind IN ('shelf', 'pallet') AND locations.id != ? "
        "GROUP BY locations.id",
        (chamber_id, exclude_location_id),
    ).fetchall()
    candidates: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for row in rows:
        aisle_no = _label_number(str(row["aisle"]), fallback=99)
        if (aisle_no <= prime_aisles) != prime:
            continue
        capacity = int(row["capacity_units"])
        occupancy = int(row["occupancy"])
        if capacity > 0 and occupancy + qty > capacity:
            continue
        distance = location_distance(str(row["aisle"]), str(row["rack"]), str(row["level"]))
        rank = (0 if capacity > 0 else 1, distance if prime else -distance, str(row["code"]))
        candidates.append(
            (
                rank,
                {
                    "location_code": row["code"],
                    "kind": row["kind"],
                    "distance": distance,
                    "free_units": (capacity - occupancy) if capacity > 0 else None,
                },
            )
        )
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def slotting_analysis(
    conn: sqlite3.Connection,
    *,
    window_days: int,
    prime_aisles: int,
    as_of: str | date | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Classify velocity and suggest relocations toward/away from prime.

    Aisles numbered (or lettered) up to ``prime_aisles`` count as prime
    space near the dock. Two misplacements are reported: A-class
    products holding stock outside prime aisles, and C-class products
    occupying prime aisles. Each suggestion names the exact stock
    position and, when a suitable slot with room exists in the same
    chamber, a concrete destination; otherwise it says so instead of
    inventing space. B-class stock is left alone.

    ``window_days`` (the velocity window) and ``prime_aisles`` are
    operator/site planning policy: the caller states both explicitly,
    because no window or prime-aisle count is built in.
    """
    require_positive_int(window_days, field="window days")
    require_positive_int(prime_aisles, field="prime aisles")
    require_positive_int(limit, field="limit")
    day = _as_of_date(as_of)
    products = _velocity_classes(conn, as_of=day, window_days=window_days)
    by_id = {product["product_id"]: product for product in products}

    positions = conn.execute(
        "SELECT lots.product_id, locations.id AS location_id, locations.code, "
        "locations.aisle, locations.rack, locations.level, locations.kind, "
        "locations.chamber_id, chambers.code AS chamber_code, "
        "SUM(stock.qty_units) AS qty_units, SUM(stock.reserved_units) AS reserved_units "
        "FROM stock "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN locations ON locations.id = stock.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "WHERE locations.status = 'active' AND locations.kind IN ('shelf', 'pallet', 'bulk') "
        "GROUP BY lots.product_id, locations.id "
        "HAVING SUM(stock.qty_units) > 0"
    ).fetchall()

    suggestions: list[dict[str, Any]] = []
    for position in positions:
        product = by_id.get(int(position["product_id"]))
        if product is None or product["velocity_class"] == "B":
            continue
        aisle_no = _label_number(str(position["aisle"]), fallback=99)
        in_prime = aisle_no <= prime_aisles
        velocity = product["velocity_class"]
        if velocity == "A" and in_prime:
            continue
        if velocity == "C" and not in_prime:
            continue
        qty = int(position["qty_units"]) - int(position["reserved_units"])
        if qty <= 0:
            continue
        target = _relocation_target(
            conn,
            chamber_id=int(position["chamber_id"]),
            qty=qty,
            prime=(velocity == "A"),
            prime_aisles=prime_aisles,
            exclude_location_id=int(position["location_id"]),
        )
        if velocity == "A":
            reason = (
                f"A-class product ({product['picked_units']} picks in {window_days} days) "
                f"stored outside prime aisles 1-{prime_aisles}"
            )
        else:
            reason = (
                f"C-class product ({product['picked_units']} picks in {window_days} days) "
                f"occupying prime aisle space"
            )
        suggestions.append(
            {
                "customer_code": product["customer_code"],
                "sku": product["sku"],
                "velocity_class": velocity,
                "picked_units": product["picked_units"],
                "from_location_code": position["code"],
                "chamber_code": position["chamber_code"],
                "distance": location_distance(
                    str(position["aisle"]), str(position["rack"]), str(position["level"])
                ),
                "qty_units": qty,
                "reserved_units": int(position["reserved_units"]),
                "to_location_code": target["location_code"] if target else None,
                "destination": target,
                "reason": reason
                + ("" if target else "; no suitable destination with room in this chamber"),
            }
        )

    suggestions.sort(
        key=lambda item: (
            0 if item["velocity_class"] == "A" else 1,
            -item["picked_units"],
            -item["qty_units"],
            item["from_location_code"],
        )
    )
    suggestions = suggestions[:limit]
    return {
        "as_of": format_date(day),
        "window_days": window_days,
        "prime_aisles": prime_aisles,
        "products": products,
        "suggestions": suggestions,
        "summary": {
            "products_classified": len(products),
            "a_class": sum(1 for p in products if p["velocity_class"] == "A"),
            "b_class": sum(1 for p in products if p["velocity_class"] == "B"),
            "c_class": sum(1 for p in products if p["velocity_class"] == "C"),
            "relocations_suggested": len(suggestions),
            "relocations_with_destination": sum(
                1 for item in suggestions if item["to_location_code"] is not None
            ),
        },
    }


# Velocity classes and location distance live in
# planning_slotting_velocity (split for size); re-exported here so
# callers see one slotting module. Imported at the bottom, after the
# functions above that use them at call time.
from frostline.planning_slotting_velocity import (  # noqa: E402
    _label_number,
    _velocity_classes,
    location_distance,
)
