"""Warehouse operations planning: replenishment and slotting.

Planning is read-only. Nothing here moves stock, books a dock, or
changes a record; each function returns an actionable plan an operator
(or a later execution step) can follow, with the reasoning attached so
the suggestion can be challenged before anyone drives a forklift.

Two plans live here:

* :func:`replenishment_plan` tops up shelf pick faces from pallet and
  bulk reserve storage, FEFO-first, ordered by how soon the pick face
  runs dry at its recent pick rate.
* :func:`slotting_analysis` classifies products by pick velocity
  (A/B/C) and flags fast movers stored far from the dock and slow
  movers occupying prime aisles, with concrete relocation targets
  where space exists.

Dock scheduling, the labour task queue, and the capacity forecast are
in :mod:`frostline.planning_schedule`.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.timeutil import format_date
from frostline.validation import require_int_range, require_positive_int


def replenishment_plan(
    conn: sqlite3.Connection,
    *,
    threshold_percent: int,
    par_level: int | None = None,
    window_days: int,
    chamber_code: str | None = None,
    as_of: str | date | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Suggest moves that refill low shelf pick faces from reserve.

    A pick face is one product stocked at one active shelf location.
    It needs replenishment when its on-hand units are at or below
    ``threshold_percent`` of its target, where the target is
    ``par_level`` when given, else the location capacity. Shelf
    locations with no rated capacity are skipped unless a par level is
    supplied, and empty shelves are not planned because nothing records
    which product belongs there.

    ``threshold_percent`` and ``window_days`` (the pick-rate window)
    are operator/site planning policy: the caller states both
    explicitly, because no threshold or window is built in.

    Suggestions are ordered by days of cover (on-hand divided by the
    product's recent daily pick rate) so the face that runs dry first
    is refilled first; faces with no recent picks sort last, by
    shortfall. Each suggestion lists exact FEFO source moves and says
    plainly when reserve stock cannot cover the shortfall.
    """
    require_int_range(threshold_percent, field="threshold percent", minimum=0, maximum=100)
    if par_level is not None:
        require_positive_int(par_level, field="par level")
    require_positive_int(window_days, field="window days")
    require_positive_int(limit, field="limit")
    day = _as_of_date(as_of)
    rates = _pick_rates(conn, as_of=day, window_days=window_days)

    chamber_filter = chamber_code.strip().upper() if chamber_code else ""
    faces = conn.execute(
        "SELECT locations.id AS location_id, locations.code AS location_code, "
        "locations.capacity_units, chambers.code AS chamber_code, "
        "products.id AS product_id, products.sku, products.name AS product_name, "
        "customers.code AS customer_code, "
        "SUM(stock.qty_units) AS on_hand, SUM(stock.reserved_units) AS reserved "
        "FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "WHERE locations.kind = 'shelf' AND locations.status = 'active' "
        "AND (? = '' OR chambers.code = ?) "
        "GROUP BY locations.id, products.id "
        "HAVING SUM(stock.qty_units) > 0",
        (chamber_filter, chamber_filter),
    ).fetchall()

    suggestions: list[dict[str, Any]] = []
    for face in faces:
        target = par_level if par_level is not None else int(face["capacity_units"])
        if target <= 0:
            continue
        on_hand = int(face["on_hand"])
        if on_hand * 100 > threshold_percent * target:
            continue
        shortfall = target - on_hand
        moves: list[dict[str, Any]] = []
        remaining = shortfall
        for source in _reserve_sources(conn, product_id=int(face["product_id"]), as_of=day):
            if remaining <= 0:
                break
            qty = min(remaining, int(source["available"]))
            moves.append(
                {
                    "lot_id": int(source["lot_id"]),
                    "lot_code": source["lot_code"],
                    "expiry_date": source["expiry_date"],
                    "from_location_code": source["location_code"],
                    "from_chamber_code": source["chamber_code"],
                    "to_location_code": face["location_code"],
                    "qty_units": qty,
                }
            )
            remaining -= qty
        rate = rates.get(int(face["product_id"]), 0.0)
        days_of_cover = round(on_hand / rate, 2) if rate > 0 else None
        suggestions.append(
            {
                "customer_code": face["customer_code"],
                "sku": face["sku"],
                "product_name": face["product_name"],
                "pick_location_code": face["location_code"],
                "chamber_code": face["chamber_code"],
                "on_hand_units": on_hand,
                "reserved_units": int(face["reserved"]),
                "target_units": target,
                "shortfall_units": shortfall,
                "suggested_units": shortfall - remaining,
                "uncovered_units": remaining,
                "pick_rate_per_day": round(rate, 3),
                "days_of_cover": days_of_cover,
                "moves": moves,
            }
        )

    suggestions.sort(
        key=lambda item: (
            item["days_of_cover"] is None,
            item["days_of_cover"] if item["days_of_cover"] is not None else 0.0,
            -item["shortfall_units"],
            item["pick_location_code"],
            item["sku"],
        )
    )
    suggestions = suggestions[:limit]
    return {
        "as_of": format_date(day),
        "threshold_percent": threshold_percent,
        "par_level": par_level,
        "window_days": window_days,
        "suggestions": suggestions,
        "summary": {
            "pick_faces_low": len(suggestions),
            "moves": sum(len(item["moves"]) for item in suggestions),
            "units_to_move": sum(item["suggested_units"] for item in suggestions),
            "uncovered_units": sum(item["uncovered_units"] for item in suggestions),
        },
    }


# Shared constants and helpers live in planning_common; re-exported
# so existing planning imports keep working.
from frostline.planning_common import SOURCE_KINDS as SOURCE_KINDS  # noqa: E402, PLC0414
from frostline.planning_common import _as_of_date as _as_of_date  # noqa: E402, PLC0414
from frostline.planning_common import _pick_rates, _reserve_sources  # noqa: E402

# Slotting lives in planning_slotting; re-exported so the public
# planning surface stays one module for callers.
from frostline.planning_slotting import slotting_analysis  # noqa: E402
from frostline.planning_slotting_velocity import location_distance  # noqa: E402

__all__ = [
    "SOURCE_KINDS",
    "location_distance",
    "replenishment_plan",
    "slotting_analysis",
]
