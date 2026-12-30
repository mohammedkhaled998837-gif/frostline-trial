"""ABC classification of products and locations under a count policy.

Split from :mod:`frostline.count_policies_schedule`;
``count_policies_schedule`` re-exports these functions so callers
have one import surface. Velocity is gross movement units touching
a location (or a product's lots) inside the policy window,
excluding ``count`` adjustments so yesterday's variance cannot
promote a location into a faster class.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.count_policies import resolve_policy
from frostline.count_policies_terms import ABC_CLASSES, _as_of, _window, abc_class
from frostline.inventory_common import PRODUCT_MOVEMENT_FROM_SQL, PRODUCT_ON_HAND_SQL
from frostline.timeutil import format_date, parse_date
from frostline.validation import capped_limit


def classify_products(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Products stocked or moved in the window, with ABC classes."""
    policy = resolve_policy(conn, policy_code)
    capped = capped_limit(limit)
    day = _as_of(as_of)
    start, end = _window(policy, day)
    rows = conn.execute(
        "SELECT products.id AS product_id, customers.code AS customer_code, "
        "products.sku, products.name, "
        "COALESCE(SUM(CASE WHEN movements.kind <> 'count' "
        "AND substr(movements.created_at, 1, 10) BETWEEN ? AND ? "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) AS velocity_units, "
        + PRODUCT_ON_HAND_SQL
        + PRODUCT_MOVEMENT_FROM_SQL
        + "HAVING velocity_units > 0 OR on_hand_units > 0 "
        "ORDER BY velocity_units DESC, customers.code, products.sku LIMIT ?",
        (start, end, capped),
    ).fetchall()
    products = [
        {
            "product_id": int(row["product_id"]),
            "customer_code": row["customer_code"],
            "sku": row["sku"],
            "name": row["name"],
            "velocity_units": int(row["velocity_units"]),
            "on_hand_units": int(row["on_hand_units"]),
            "abc_class": abc_class(policy, int(row["velocity_units"])),
        }
        for row in rows
    ]
    return {
        "policy_code": policy["code"],
        "as_of": format_date(day),
        "window_start": start,
        "window_end": end,
        "products": products,
        "summary": {
            "products_classified": len(products),
            **{
                f"{klass.lower()}_class": sum(1 for item in products if item["abc_class"] == klass)
                for klass in ABC_CLASSES
            },
        },
    }


def location_rows(
    conn: sqlite3.Connection, policy: sqlite3.Row, as_of: date
) -> list[dict[str, Any]]:
    """Every active location with class, last count, and due date."""
    start, end = _window(policy, as_of)
    rows = conn.execute(
        "SELECT locations.id AS location_id, locations.code AS location_code, "
        "locations.kind AS location_kind, chambers.code AS chamber_code, "
        "COALESCE(SUM(CASE WHEN movements.kind <> 'count' "
        "AND substr(movements.created_at, 1, 10) BETWEEN ? AND ? "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) AS velocity_units, "
        "(SELECT MAX(counts.completed_at) FROM counts "
        "WHERE counts.location_id = locations.id "
        "AND counts.status = 'completed') AS last_counted_at, "
        "(SELECT counts.id FROM counts "
        "WHERE counts.location_id = locations.id AND counts.status = 'open' "
        "ORDER BY counts.id LIMIT 1) AS open_count_id, "
        "(SELECT COALESCE(SUM(stock.qty_units), 0) FROM stock "
        "WHERE stock.location_id = locations.id) AS units_stored "
        "FROM locations "
        "JOIN chambers ON chambers.id = locations.chamber_id "
        "LEFT JOIN movements ON movements.from_location_id = locations.id "
        "OR movements.to_location_id = locations.id "
        "WHERE locations.status = 'active' "
        "GROUP BY locations.id "
        "ORDER BY velocity_units DESC, locations.code",
        (start, end),
    ).fetchall()
    frequencies = {
        "A": int(policy["a_frequency_days"]),
        "B": int(policy["b_frequency_days"]),
        "C": int(policy["c_frequency_days"]),
    }
    locations: list[dict[str, Any]] = []
    for row in rows:
        velocity = int(row["velocity_units"])
        klass = abc_class(policy, velocity)
        frequency = frequencies[klass]
        last = str(row["last_counted_at"] or "")
        due_beyond_calendar = False
        if last:
            try:
                due = parse_date(last[:10], field="last counted") + timedelta(days=frequency)
            except OverflowError:
                due = date.max
                due_beyond_calendar = True
            days_overdue: int | None = (as_of - due).days
        else:
            due = as_of
            days_overdue = None
        locations.append(
            {
                "location_id": int(row["location_id"]),
                "location_code": row["location_code"],
                "location_kind": row["location_kind"],
                "chamber_code": row["chamber_code"],
                "velocity_units": velocity,
                "abc_class": klass,
                "frequency_days": frequency,
                "units_stored": int(row["units_stored"]),
                "last_counted_at": last,
                "never_counted": not last,
                "due_date": format_date(due),
                "is_due": due <= as_of and not due_beyond_calendar,
                "due_beyond_calendar": due_beyond_calendar,
                "days_overdue": days_overdue,
                "open_count_id": (
                    int(row["open_count_id"]) if row["open_count_id"] is not None else None
                ),
            }
        )
    return locations


def classify_locations(
    conn: sqlite3.Connection,
    *,
    policy_code: str | None = None,
    as_of: str | date | None = None,
) -> dict[str, Any]:
    """Active locations with ABC class and due judgement."""
    policy = resolve_policy(conn, policy_code)
    day = _as_of(as_of)
    locations = location_rows(conn, policy, day)
    start, end = _window(policy, day)
    return {
        "policy_code": policy["code"],
        "as_of": format_date(day),
        "window_start": start,
        "window_end": end,
        "locations": locations,
        "summary": {
            "locations_classified": len(locations),
            **{
                f"{klass.lower()}_class": sum(1 for item in locations if item["abc_class"] == klass)
                for klass in ABC_CLASSES
            },
            "due": sum(1 for item in locations if item["is_due"]),
            "never_counted": sum(1 for item in locations if item["never_counted"]),
        },
    }
