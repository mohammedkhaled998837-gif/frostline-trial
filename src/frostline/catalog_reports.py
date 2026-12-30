"""Customer reporting: one customer's footprint across the warehouse.

Split from ``catalog`` (customers, products, and the temperature-class
compatibility table); the public name is re-exported there so callers
see one module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog import _OPEN_ORDER_STATUSES, _enrich_customer, require_customer
from frostline.money import format_money


def customer_summary(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """One customer's footprint: products, stock, orders, and balance."""
    customer = require_customer(conn, code)
    customer_id = int(customer["id"])
    products = conn.execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS active "
        "FROM products WHERE customer_id = ?",
        (customer_id,),
    ).fetchone()
    stock = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS units, "
        "COALESCE(SUM(s.reserved_units), 0) AS reserved, "
        "COUNT(DISTINCT CASE WHEN s.qty_units > 0 THEN s.lot_id END) AS lots "
        "FROM stock s "
        "JOIN lots l ON l.id = s.lot_id "
        "JOIN products p ON p.id = l.product_id "
        "WHERE p.customer_id = ?",
        (customer_id,),
    ).fetchone()
    status_placeholders = ", ".join("?" for _ in _OPEN_ORDER_STATUSES)
    open_orders = conn.execute(
        "SELECT COUNT(*) AS n FROM orders WHERE customer_id = ? "  # noqa: S608
        f"AND status IN ({status_placeholders})",
        [customer_id, *_OPEN_ORDER_STATUSES],
    ).fetchone()
    invoices = conn.execute(
        "SELECT COALESCE(SUM(total_cents - paid_cents), 0) AS unpaid, COUNT(*) AS n "
        "FROM invoices WHERE customer_id = ? AND status IN ('issued', 'overdue')",
        (customer_id,),
    ).fetchone()
    unpaid = int(invoices["unpaid"])
    credit_limit = int(customer["credit_limit_cents"])
    summary = _enrich_customer(customer)
    summary.update(
        {
            "product_count": int(products["total"]),
            "active_product_count": int(products["active"] or 0),
            "stock_units": int(stock["units"]),
            "reserved_units": int(stock["reserved"]),
            "lot_count": int(stock["lots"]),
            "open_orders": int(open_orders["n"]),
            "unpaid_invoice_count": int(invoices["n"]),
            "unpaid_cents": unpaid,
            "unpaid": format_money(unpaid),
            # Zero limit means "not configured", so headroom is unknown.
            "credit_available_cents": None if credit_limit == 0 else credit_limit - unpaid,
        }
    )
    return summary
