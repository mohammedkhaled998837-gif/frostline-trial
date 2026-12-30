"""Product maintenance: field updates and status changes.

Split from :mod:`frostline.catalog_products` at the size seam; the
functions are re-exported there, so callers keep one import. The
temperature class cannot change while stock is on hand, and
discontinuing a product stops new receipts and orders while stock
already held can still be picked and shipped.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any

from frostline import db as db_module
from frostline.catalog import (
    PRODUCT_STATUSES,
    TEMP_CLASSES,
    audit_product,
    validate_allowed_chamber_kinds,
)
from frostline.catalog_products import _enrich_product, get_product, require_product
from frostline.errors import StateError
from frostline.validation import require_choice, require_non_negative_int, require_text


def _units_on_hand(conn: sqlite3.Connection, product_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS units FROM stock s "
        "JOIN lots l ON l.id = s.lot_id WHERE l.product_id = ?",
        (product_id,),
    ).fetchone()
    return int(row["units"])


def update_product(
    conn: sqlite3.Connection,
    customer_code: str,
    sku: str,
    *,
    name: str | None = None,
    unit: str | None = None,
    temp_class: str | None = None,
    allowed_chamber_kinds: Iterable[str] | str | None = None,
    shelf_life_days: int | None = None,
    weight_grams: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Update product fields.

    The temperature class cannot change while stock is on hand: the
    pallets already sit in chambers chosen for the old class, and
    reclassifying on paper would strand them in the wrong temperature.
    Stating or changing the allowed chamber kinds is allowed with
    stock on hand — it governs future placements, and a product whose
    kinds were never stated must be fixable without emptying it first.
    """
    current = require_product(conn, customer_code, sku)
    changes: dict[str, object] = {}
    if name is not None:
        changes["name"] = require_text(name, field="product name")
    if unit is not None:
        changes["unit"] = require_text(unit, field="unit", max_length=32).lower()
    if temp_class is not None:
        clean_class = require_choice(temp_class, TEMP_CLASSES, field="temperature class")
        if clean_class != current["temp_class"]:
            on_hand = _units_on_hand(conn, int(current["id"]))
            if on_hand > 0:
                raise StateError(
                    f"product {current['customer_code']}/{current['sku']} has "
                    f"{on_hand} units on hand; its temperature class cannot change "
                    "until the stock is gone"
                )
            changes["temp_class"] = clean_class
    if allowed_chamber_kinds is not None:
        changes["allowed_chamber_kinds"] = ",".join(
            validate_allowed_chamber_kinds(allowed_chamber_kinds)
        )
    if shelf_life_days is not None:
        changes["shelf_life_days"] = require_non_negative_int(
            shelf_life_days, field="shelf life days"
        )
    if weight_grams is not None:
        changes["weight_grams"] = require_non_negative_int(weight_grams, field="weight grams")
    changes = {key: value for key, value in changes.items() if value != current[key]}
    if not changes:
        return _enrich_product(current)
    assignments = ", ".join(f"{name_} = ?" for name_ in changes)
    with db_module.transaction(conn):
        conn.execute(
            f"UPDATE products SET {assignments} WHERE id = ?",  # noqa: S608
            [*changes.values(), int(current["id"])],
        )
        audit_product(
            conn,
            actor,
            "update",
            int(current["id"]),
            {
                "customer": str(current["customer_code"]),
                "sku": str(current["sku"]),
                "changes": changes,
            },
        )
    return get_product(conn, str(current["customer_code"]), str(current["sku"]))


def set_product_status(
    conn: sqlite3.Connection,
    customer_code: str,
    sku: str,
    status: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Discontinue or reactivate a product.

    Discontinuing stops new receipts and orders (enforced by those
    services); stock already held can still be picked and shipped.
    """
    current = require_product(conn, customer_code, sku)
    new_status = require_choice(status, PRODUCT_STATUSES, field="product status")
    if new_status == current["status"]:
        raise StateError(
            f"product {current['customer_code']}/{current['sku']} is already {new_status}"
        )
    with db_module.transaction(conn):
        conn.execute(
            "UPDATE products SET status = ? WHERE id = ?",
            (new_status, int(current["id"])),
        )
        audit_product(
            conn,
            actor,
            "status",
            int(current["id"]),
            {
                "customer": str(current["customer_code"]),
                "sku": str(current["sku"]),
                "from": str(current["status"]),
                "to": new_status,
            },
        )
    return get_product(conn, str(current["customer_code"]), str(current["sku"]))
