"""Products: what each customer stores, and its stock position.

Split out of :mod:`frostline.catalog` (which owns customers) to keep
both files focused. The public product functions are re-exported
from ``catalog``, so callers may import them from either module.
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
    parse_allowed_chamber_kinds,
    require_customer,
    validate_allowed_chamber_kinds,
)
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    choice_clause,
    presented_page,
    require_choice,
    require_code,
    require_non_negative_int,
    require_text,
    status_search_clauses,
)

_PRODUCT_SELECT = """
SELECT p.*, c.code AS customer_code
FROM products p
JOIN customers c ON c.id = p.customer_id
"""


def _enrich_product(row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    kinds = parse_allowed_chamber_kinds(record.get("allowed_chamber_kinds"))
    record["allowed_chamber_kinds"] = list(kinds)
    record["allowed_chamber_kinds_stated"] = bool(kinds)
    return record


def require_product(conn: sqlite3.Connection, customer_code: str, sku: str) -> sqlite3.Row:
    """Fetch a product row by customer code and SKU, or raise."""
    customer = require_customer(conn, customer_code)
    normalized_sku = require_code(sku, field="SKU")
    row = conn.execute(
        f"{_PRODUCT_SELECT} WHERE p.customer_id = ? AND p.sku = ?",
        (int(customer["id"]), normalized_sku),
    ).fetchone()
    if row is None:
        raise NotFoundError("product", f"{customer['code']}/{normalized_sku}")
    return row  # type: ignore[no-any-return]


def get_product(conn: sqlite3.Connection, customer_code: str, sku: str) -> dict[str, Any]:
    return _enrich_product(require_product(conn, customer_code, sku))


def create_product(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    sku: str,
    name: str,
    unit: str = "case",
    temp_class: str | None = None,
    allowed_chamber_kinds: Iterable[str] | str | None = None,
    shelf_life_days: int = 0,
    weight_grams: int = 0,
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a product for a customer.

    The operator states the temperature class and which chamber
    kinds may hold the goods, both from the product specification;
    there is no default class and no built-in compatibility table is
    enforced. A product created without stated kinds is recorded as
    unstated and refused at putaway until the operator states them.
    ``shelf_life_days`` of zero means the product carries no standard
    shelf life and lot expiry is taken from the delivery paperwork.
    """
    if temp_class is None:
        raise ValidationError(
            "temperature class is required: choose frozen, chilled, or "
            "ambient from the product specification; Frostline does "
            "not assume a class"
        )
    customer = require_customer(conn, customer_code)
    if customer["status"] == "closed":
        raise StateError(f"customer {customer['code']} is closed; products cannot be added")
    normalized_sku = require_code(sku, field="SKU")
    clean_name = require_text(name, field="product name")
    clean_unit = require_text(unit, field="unit", max_length=32).lower()
    clean_class = require_choice(temp_class, TEMP_CLASSES, field="temperature class")
    clean_kinds = (
        validate_allowed_chamber_kinds(allowed_chamber_kinds)
        if allowed_chamber_kinds is not None
        else ()
    )
    shelf_life = require_non_negative_int(shelf_life_days, field="shelf life days")
    weight = require_non_negative_int(weight_grams, field="weight grams")
    existing = conn.execute(
        "SELECT id FROM products WHERE customer_id = ? AND sku = ?",
        (int(customer["id"]), normalized_sku),
    ).fetchone()
    if existing is not None:
        raise ConflictError(
            f"customer {customer['code']} already has a product with SKU {normalized_sku}"
        )
    with db_module.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO products (customer_id, sku, name, unit, temp_class, "
            "allowed_chamber_kinds, shelf_life_days, weight_grams, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                int(customer["id"]),
                normalized_sku,
                clean_name,
                clean_unit,
                clean_class,
                ",".join(clean_kinds) if clean_kinds else None,
                shelf_life,
                weight,
                now_ts(),
            ),
        )
        audit_product(
            conn,
            actor,
            "create",
            int(cursor.lastrowid or 0),
            {
                "customer": str(customer["code"]),
                "sku": normalized_sku,
                "temp_class": clean_class,
                "allowed_chamber_kinds": list(clean_kinds),
            },
        )
    return get_product(conn, str(customer["code"]), normalized_sku)


def list_products(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    temp_class: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Products by customer and SKU, with the usual filters."""
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        customer = require_customer(conn, customer_code)
        clauses.append("p.customer_id = ?")
        params.append(int(customer["id"]))
    choice_clause(
        clauses, params, "p.temp_class", temp_class, TEMP_CLASSES, field="temperature class"
    )
    extra_clauses, extra_params = status_search_clauses(
        status=status,
        choices=PRODUCT_STATUSES,
        field="product status",
        search=search,
        search_columns=("p.sku", "p.name"),
        status_column="p.status",
    )
    clauses.extend(extra_clauses)
    params.extend(extra_params)
    return presented_page(
        conn,
        _PRODUCT_SELECT,
        clauses,
        params,
        order_by="c.code, p.sku",
        limit=limit,
        offset=offset,
        present=_enrich_product,
    )


def product_summary(conn: sqlite3.Connection, customer_code: str, sku: str) -> dict[str, Any]:
    """A product's stock position across every lot and location."""
    product = require_product(conn, customer_code, sku)
    product_id = int(product["id"])
    stock = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS units, "
        "COALESCE(SUM(s.reserved_units), 0) AS reserved, "
        "COUNT(DISTINCT CASE WHEN s.qty_units > 0 THEN s.lot_id END) AS lots, "
        "COUNT(DISTINCT CASE WHEN s.qty_units > 0 THEN s.location_id END) AS locations "
        "FROM stock s JOIN lots l ON l.id = s.lot_id WHERE l.product_id = ?",
        (product_id,),
    ).fetchone()
    expiry = conn.execute(
        "SELECT MIN(l.expiry_date) AS earliest FROM lots l "
        "JOIN stock s ON s.lot_id = l.id "
        "WHERE l.product_id = ? AND s.qty_units > 0 AND l.expiry_date != ''",
        (product_id,),
    ).fetchone()
    units = int(stock["units"])
    reserved = int(stock["reserved"])
    summary = _enrich_product(product)
    summary.update(
        {
            "units_on_hand": units,
            "units_reserved": reserved,
            "units_available": units - reserved,
            "lot_count": int(stock["lots"]),
            "location_count": int(stock["locations"]),
            "earliest_expiry": expiry["earliest"] or None,
        }
    )
    return summary


# Product maintenance lives in ``catalog_products_update`` (split for
# size); re-exported here so callers see one product module.
from frostline.catalog_products_update import _units_on_hand as _units_on_hand  # noqa: E402, PLC0414
from frostline.catalog_products_update import (  # noqa: E402
    set_product_status as set_product_status,  # noqa: PLC0414
)
from frostline.catalog_products_update import update_product as update_product  # noqa: E402, PLC0414
