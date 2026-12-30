"""Customers: registration, lookup, and listing.

Split out of :mod:`frostline.catalog`, which keeps customer
updates and status transitions alongside the product and report
re-exports. The names here are re-exported from ``catalog``, so
callers may import them from either module. The shared lookup,
presentation, and audit helpers live here because registration
and listing are their first users; the update paths in
``catalog`` read them back through that re-export.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    ListKwargs,
    optional_email,
    optional_text,
    registry_page,
    require_code,
    require_non_negative_int,
    require_text,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack

CUSTOMER_STATUSES = ("active", "suspended", "closed")
_audit_customer = audit.entity_recorder("customer", "customer")


def _enrich_customer(row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    record["credit_limit"] = format_money(int(record["credit_limit_cents"]))
    return record


def require_customer(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a customer row by code (any case) or raise NotFoundError."""
    normalized = require_code(code, field="customer code")
    row = conn.execute("SELECT * FROM customers WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("customer", normalized)
    return row  # type: ignore[no-any-return]


def get_customer(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    return _enrich_customer(require_customer(conn, code))


def create_customer(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    email: str = "",
    phone: str = "",
    billing_terms_days: int | None = None,
    credit_limit_cents: int = 0,
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a customer.

    Billing terms are contractual: the operator states them from the
    customer agreement, so there is no default to fall back on. A
    credit limit of zero means no limit has been configured, not
    that the customer may never owe anything; billing checks treat it
    as unlimited until a real limit is set.
    """
    if billing_terms_days is None:
        raise ValidationError(
            "billing terms days is required: state the payment terms "
            "from the customer agreement (for example 0 for payment on "
            "invoice, or 14); Frostline does not assume terms"
        )
    normalized = require_code(code, field="customer code")
    clean_name = require_text(name, field="customer name")
    clean_email = optional_email(email)
    clean_phone = optional_text(phone, field="phone", max_length=40)
    terms = require_non_negative_int(billing_terms_days, field="billing terms days")
    credit = require_non_negative_int(credit_limit_cents, field="credit limit")
    existing = conn.execute("SELECT id FROM customers WHERE code = ?", (normalized,)).fetchone()
    if existing is not None:
        raise ConflictError(f"customer code {normalized} already exists")
    with db_module.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO customers (code, name, email, phone, billing_terms_days, "
            "credit_limit_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
            (normalized, clean_name, clean_email, clean_phone, terms, credit, now_ts()),
        )
        _audit_customer(
            conn,
            actor,
            "create",
            int(cursor.lastrowid or 0),
            {"code": normalized, "name": clean_name},
        )
    return get_customer(conn, normalized)


def list_customers(conn: sqlite3.Connection, **kwargs: Unpack[ListKwargs]) -> list[dict[str, Any]]:
    """Customers by code, optionally filtered by status or a search term."""
    return registry_page(
        conn,
        "customers",
        choices=CUSTOMER_STATUSES,
        field="customer status",
        search_columns=("code", "name"),
        present=_enrich_customer,
        default_limit=500,
        **kwargs,
    )
