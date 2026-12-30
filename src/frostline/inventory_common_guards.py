"""Placement guards for the inventory services.

Split from :mod:`frostline.inventory_common` (which re-exports these
names) so each module stays reviewable. A location must be writable,
temperature-compatible with the lot's product, and have room before
stock is placed in it.
"""

from __future__ import annotations

import sqlite3

from frostline.catalog_temperature import parse_allowed_chamber_kinds
from frostline.errors import CapacityError, StateError

# Dock and quarantine locations are exempt from the placement guard:
# stock passes through them on its way somewhere colder, and a
# suspect pallet must be isolatable anywhere. Everywhere else the
# chamber kinds the operator stated for the product decide; there is
# no built-in temperature-class table to fall back on.
_EXEMPT_LOCATION_KINDS = ("dock", "quarantine")


def ensure_location_writable(location: sqlite3.Row) -> None:
    """Reject writes into blocked locations or non-active chambers."""
    if location["status"] != "active":
        raise StateError(
            f"location {location['code']} is {location['status']} and cannot "
            "receive or release stock"
        )
    if location["chamber_status"] != "active":
        raise StateError(
            f"chamber {location['chamber_code']} is {location['chamber_status']}; "
            f"location {location['code']} cannot be used until it is active again"
        )


def ensure_temperature_compatible(
    conn: sqlite3.Connection, lot: sqlite3.Row, location: sqlite3.Row
) -> None:
    """Reject storing a product outside its operator-stated kinds.

    A product whose allowed chamber kinds were never stated is
    refused here, naming the choice to make, instead of being judged
    by a built-in table.
    """
    if location["kind"] in _EXEMPT_LOCATION_KINDS:
        return
    product = conn.execute(
        "SELECT temp_class, sku, allowed_chamber_kinds FROM products WHERE id = ?",
        (lot["product_id"],),
    ).fetchone()
    if product is None:
        return
    allowed = parse_allowed_chamber_kinds(product["allowed_chamber_kinds"])
    if not allowed:
        raise StateError(
            f"product {product['sku']} has no operator-stated allowed chamber "
            "kinds; state them on the product (from the product specification) "
            f"before putaway into {location['chamber_kind']} chamber "
            f"{location['chamber_code']} (location {location['code']})"
        )
    if location["chamber_kind"] not in allowed:
        raise StateError(
            f"product {product['sku']} is {product['temp_class']} and cannot be stored "
            f"in {location['chamber_kind']} chamber {location['chamber_code']} "
            f"(location {location['code']}); allowed chamber kinds stated for "
            f"this product: {', '.join(allowed)}"
        )


def ensure_capacity(conn: sqlite3.Connection, location: sqlite3.Row, added_units: int) -> None:
    """Reject additions that would overfill a location.

    A capacity of zero means the location is unmetered (bulk floor
    space, a dock) and accepts any quantity.
    """
    capacity = int(location["capacity_units"])
    if capacity <= 0:
        return
    row = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS used FROM stock WHERE location_id = ?",
        (location["id"],),
    ).fetchone()
    used = int(row["used"])
    if used + added_units > capacity:
        raise CapacityError(
            f"location {location['code']} holds {used} of {capacity} units; "
            f"adding {added_units} would exceed capacity by "
            f"{used + added_units - capacity}"
        )
