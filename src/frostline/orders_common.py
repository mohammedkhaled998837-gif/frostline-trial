"""Shared order lookups and detail assembly.

Split from :mod:`frostline.orders` so creation, FEFO allocation
(:mod:`frostline.orders_allocation`), picking
(:mod:`frostline.orders_fulfilment`), and pack/ship/cancel
(:mod:`frostline.orders_shipping`) all resolve orders, lines, and
allocations the same way. Movement sign conventions, shared with the
inventory ledger:

- ``pick``: negative quantity, ``from_location_id`` is the pick slot.
- ``return`` (cancel after picking): positive quantity back into the
  allocation location.
- ``ship``: negative quantity with both locations NULL. Units left
  their slot at pick time; the ship row records the staging-to-carrier
  leg without double-counting location balances.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.validation import require_code

ORDER_STATUSES = (
    "draft",
    "confirmed",
    "picking",
    "packed",
    "shipped",
    "delivered",
    "cancelled",
)


def _customer_by_code(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="customer code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM customers WHERE UPPER(code) = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("customer", normalized)
    return row


def _product_for_customer(conn: sqlite3.Connection, customer_id: int, sku: str) -> sqlite3.Row:
    normalized = require_code(sku, field="sku")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM products WHERE customer_id = ? AND UPPER(sku) = ?",
        (customer_id, normalized),
    ).fetchone()
    if row is None:
        raise NotFoundError("product", normalized)
    return row


def _order_row(conn: sqlite3.Connection, reference: str) -> sqlite3.Row:
    normalized = require_code(reference, field="order reference")
    row: sqlite3.Row | None = conn.execute(
        "SELECT o.*, c.code AS customer_code, c.name AS customer_name, "
        "c.status AS customer_status, c.credit_limit_cents "
        "FROM orders o JOIN customers c ON c.id = o.customer_id "
        "WHERE UPPER(o.reference) = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("order", normalized)
    return row


def _require_status(order: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    if order["status"] not in allowed:
        raise StateError(
            f"order {order['reference']} is {order['status']}; "
            f"cannot {action} (requires {' or '.join(allowed)})"
        )


def _lines(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT ol.*, p.sku, p.name AS product_name, p.unit "
            "FROM order_lines ol JOIN products p ON p.id = ol.product_id "
            "WHERE ol.order_id = ? ORDER BY ol.id",
            (order_id,),
        )
    )


def _allocations(conn: sqlite3.Connection, order_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT a.*, l.lot_code, l.expiry_date, loc.code AS location_code, "
            "loc.aisle, loc.rack, loc.level, loc.position, ch.code AS chamber_code, "
            "p.sku "
            "FROM allocations a "
            "JOIN order_lines ol ON ol.id = a.order_line_id "
            "JOIN products p ON p.id = ol.product_id "
            "JOIN lots l ON l.id = a.lot_id "
            "JOIN locations loc ON loc.id = a.location_id "
            "JOIN chambers ch ON ch.id = loc.chamber_id "
            "WHERE ol.order_id = ? ORDER BY a.id",
            (order_id,),
        )
    )


def _order_dict(conn: sqlite3.Connection, order: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(order)
    lines: list[dict[str, Any]] = []
    allocations = _allocations(conn, int(order["id"]))
    for line in _lines(conn, int(order["id"])):
        line_allocs = [a for a in allocations if a["order_line_id"] == line["id"]]
        reserved = sum(int(a["qty_units"]) for a in line_allocs if a["status"] == "reserved")
        entry = row_to_dict(line)
        entry["qty_reserved"] = reserved
        entry["qty_short"] = max(0, int(line["qty_ordered"]) - int(line["qty_picked"]) - reserved)
        entry["allocations"] = [row_to_dict(a) for a in line_allocs]
        lines.append(entry)
    ordered = sum(int(line["qty_ordered"]) for line in lines)
    picked = sum(int(line["qty_picked"]) for line in lines)
    shipped = sum(int(line["qty_shipped"]) for line in lines)
    result["lines"] = lines
    result["qty_ordered"] = ordered
    result["qty_picked"] = picked
    result["qty_shipped"] = shipped
    result["picked_pct"] = round(100.0 * picked / ordered, 1) if ordered else 0.0
    result["shipped_pct"] = round(100.0 * shipped / ordered, 1) if ordered else 0.0
    return result


def get_order(conn: sqlite3.Connection, reference: str) -> dict[str, Any]:
    """One order with lines, allocations, and pick/ship progress."""
    return _order_dict(conn, _order_row(conn, reference))
