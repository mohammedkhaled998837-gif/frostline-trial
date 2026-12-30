"""Customers and the products they store with the warehouse.

A cold store rarely owns what it holds: customers own products, and
the warehouse charges them for space and handling. A product therefore
belongs to exactly one customer, and its SKU only has to be unique
within that customer — two customers may both store a ``SKU-100``.

Each product carries a temperature class (frozen, chilled, ambient)
and the chamber kinds the operator stated may hold it; placement
services enforce that stated list. The table in
:mod:`frostline.catalog_temperature` is only Frostline's labelled
suggestion for that choice, never enforced on its own; it is
re-exported here.

Product operations live in :mod:`frostline.catalog_products` and are
re-exported here, so ``catalog.create_product`` and friends keep
working for callers that think of customers and products as one
catalog. The customer footprint report lives in
:mod:`frostline.catalog_reports` and is likewise re-exported.
Customer registration, lookup, and listing live in
:mod:`frostline.catalog_customers` and are re-exported here;
customer updates and status transitions remain below.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_non_negative_int,
    require_text,
)

PRODUCT_STATUSES = ("active", "discontinued")

# Order statuses that still represent work the warehouse owes.
_OPEN_ORDER_STATUSES = ("draft", "confirmed", "picking", "packed")
audit_product = audit.entity_recorder("product", "product")


def update_customer(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    billing_terms_days: int | None = None,
    credit_limit_cents: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Update contact and billing fields. Closed customers are frozen."""
    current = require_customer(conn, code)
    if current["status"] == "closed":
        raise StateError(f"customer {current['code']} is closed and cannot be updated")
    changes: dict[str, object] = {}
    if name is not None:
        changes["name"] = require_text(name, field="customer name")
    if email is not None:
        changes["email"] = optional_email(email)
    if phone is not None:
        changes["phone"] = optional_text(phone, field="phone", max_length=40)
    if billing_terms_days is not None:
        changes["billing_terms_days"] = require_non_negative_int(
            billing_terms_days, field="billing terms days"
        )
    if credit_limit_cents is not None:
        changes["credit_limit_cents"] = require_non_negative_int(
            credit_limit_cents, field="credit limit"
        )
    changes = {key: value for key, value in changes.items() if value != current[key]}
    if not changes:
        return _enrich_customer(current)
    assignments = ", ".join(f"{name_} = ?" for name_ in changes)
    with db_module.transaction(conn):
        conn.execute(
            f"UPDATE customers SET {assignments} WHERE id = ?",  # noqa: S608
            [*changes.values(), int(current["id"])],
        )
        _audit_customer(
            conn,
            actor,
            "update",
            int(current["id"]),
            {"code": str(current["code"]), "changes": changes},
        )
    return get_customer(conn, str(current["code"]))


def set_customer_status(
    conn: sqlite3.Connection,
    code: str,
    status: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move a customer between active, suspended, and closed.

    Closed is terminal: the account, its products, and its history stay
    readable forever, but nothing new may be done in its name. A
    suspended customer keeps its stock and history; order services
    refuse new work until it is reactivated.
    """
    current = require_customer(conn, code)
    new_status = require_choice(status, CUSTOMER_STATUSES, field="customer status")
    if current["status"] == "closed":
        raise StateError(f"customer {current['code']} is closed; that cannot be undone")
    if new_status == current["status"]:
        raise StateError(f"customer {current['code']} is already {new_status}")
    with db_module.transaction(conn):
        conn.execute(
            "UPDATE customers SET status = ? WHERE id = ?",
            (new_status, int(current["id"])),
        )
        _audit_customer(
            conn,
            actor,
            "status",
            int(current["id"]),
            {"code": str(current["code"]), "from": str(current["status"]), "to": new_status},
        )
    return get_customer(conn, str(current["code"]))


# Customer registration/lookup/listing (catalog_customers) is
# re-exported here and must load before catalog_products and
# catalog_reports, which read require_customer and _enrich_customer
# from this module; the update paths above read them at call time.
from frostline.catalog_customers import (  # noqa: E402, I001
    CUSTOMER_STATUSES,
    _audit_customer,
    create_customer,
    get_customer,
    list_customers,
    require_customer,
)
from frostline.catalog_customers import _enrich_customer as _enrich_customer  # noqa: E402, PLC0414

# The temperature table (catalog_temperature) is re-exported here and
# must load before catalog_products, which reads TEMP_CLASSES and
# TEMP_CLASS_CHAMBERS from this module. Product operations and
# customer_summary likewise import from here, hence the bottom imports.
from frostline.catalog_temperature import (  # noqa: E402
    CHAMBER_KINDS,
    TEMP_CLASS_CHAMBERS,
    TEMP_CLASSES,
    chamber_kinds_for,
    is_compatible,
    parse_allowed_chamber_kinds,
    require_compatible,
    validate_allowed_chamber_kinds,
)
from frostline.catalog_products import (  # noqa: E402
    create_product,
    get_product,
    list_products,
    product_summary,
    require_product,
    set_product_status,
    update_product,
)
from frostline.catalog_reports import customer_summary  # noqa: E402

__all__ = [
    "CHAMBER_KINDS",
    "CUSTOMER_STATUSES",
    "PRODUCT_STATUSES",
    "TEMP_CLASSES",
    "TEMP_CLASS_CHAMBERS",
    "chamber_kinds_for",
    "create_customer",
    "create_product",
    "customer_summary",
    "get_customer",
    "get_product",
    "is_compatible",
    "list_customers",
    "list_products",
    "parse_allowed_chamber_kinds",
    "product_summary",
    "require_compatible",
    "require_customer",
    "require_product",
    "set_customer_status",
    "set_product_status",
    "update_customer",
    "update_product",
    "validate_allowed_chamber_kinds",
]
