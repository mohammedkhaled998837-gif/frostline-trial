"""Shared lookups and guards for the inventory services.

Lots, stock, and the movement ledger live in :mod:`frostline.inventory`
and :mod:`frostline.inventory_queries`; both resolve operator-facing
codes (customer code, SKU, lot code, location code) through the helpers
here so a record is found the same way, and rejected for the same
reasons, no matter which operation touches it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.validation import require_code

LOT_STATUSES = ("available", "quarantine", "damaged", "expired", "depleted")
ADD_KINDS = ("receive", "opening", "putaway", "return")
REMOVE_KINDS = ("pick", "ship", "damage", "dispose")
ADJUST_KINDS = ("adjust", "count")
MOVEMENT_KINDS = (
    "receive",
    "opening",
    "putaway",
    "move",
    "pick",
    "ship",
    "adjust",
    "damage",
    "dispose",
    "return",
    "count",
)

# Product velocity reports (count-policy ABC classification, slotting
# analysis) share the on-hand subquery and the product/customer/lot/
# movement join shape; only the velocity expression, the HAVING alias,
# and the ordering differ per report, so the shared fragments live
# here once. Both fragments assume ``products`` is the driving table.
PRODUCT_ON_HAND_SQL = (
    "COALESCE((SELECT SUM(stock.qty_units) FROM stock "
    "JOIN lots AS stocked ON stocked.id = stock.lot_id "
    "WHERE stocked.product_id = products.id), 0) AS on_hand_units "
)
PRODUCT_MOVEMENT_FROM_SQL = (
    "FROM products "
    "JOIN customers ON customers.id = products.customer_id "
    "LEFT JOIN lots ON lots.product_id = products.id "
    "LEFT JOIN movements ON movements.lot_id = lots.id "
    "GROUP BY products.id "
)


def customer_row(conn: sqlite3.Connection, customer_code: str) -> sqlite3.Row:
    code = require_code(customer_code, field="customer code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM customers WHERE code = ?", (code,)
    ).fetchone()
    if row is None:
        raise NotFoundError("customer", code)
    return row


def product_row(conn: sqlite3.Connection, customer_code: str, sku: str) -> sqlite3.Row:
    customer = customer_row(conn, customer_code)
    clean_sku = require_code(sku, field="sku")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM products WHERE customer_id = ? AND sku = ?",
        (customer["id"], clean_sku),
    ).fetchone()
    if row is None:
        raise NotFoundError("product", f"{customer['code']}:{clean_sku}")
    return row


def product_label(conn: sqlite3.Connection, product_id: int) -> str:
    row = conn.execute(
        "SELECT c.code AS customer_code, p.sku AS sku FROM products p "
        "JOIN customers c ON c.id = p.customer_id WHERE p.id = ?",
        (product_id,),
    ).fetchone()
    if row is None:
        return f"product {product_id}"
    return f"{row['customer_code']}:{row['sku']}"


def lot_row(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
    if row is None:
        raise NotFoundError("lot", lot_id)
    return row


def location_row(conn: sqlite3.Connection, location_code: str) -> sqlite3.Row:
    """Fetch a location joined with its chamber's code, kind, and status."""
    code = require_code(location_code, field="location code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT l.*, ch.code AS chamber_code, ch.kind AS chamber_kind, "
        "ch.status AS chamber_status FROM locations l "
        "JOIN chambers ch ON ch.id = l.chamber_id WHERE l.code = ?",
        (code,),
    ).fetchone()
    if row is None:
        raise NotFoundError("location", code)
    return row


def lot_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """A lot row enriched with its product identity and stock totals."""
    result = row_to_dict(row)
    product = conn.execute(
        "SELECT c.code AS customer_code, p.sku AS sku, p.name AS product_name, "
        "p.unit AS unit, p.temp_class AS temp_class FROM products p "
        "JOIN customers c ON c.id = p.customer_id WHERE p.id = ?",
        (row["product_id"],),
    ).fetchone()
    if product is not None:
        result.update(row_to_dict(product))
    totals = conn.execute(
        "SELECT COALESCE(SUM(qty_units), 0) AS on_hand, "
        "COALESCE(SUM(reserved_units), 0) AS reserved FROM stock WHERE lot_id = ?",
        (row["id"],),
    ).fetchone()
    result["on_hand_units"] = int(totals["on_hand"])
    result["reserved_units"] = int(totals["reserved"])
    result["available_units"] = result["on_hand_units"] - result["reserved_units"]
    return result


def stock_dict(conn: sqlite3.Connection, lot_id: int, location_id: int) -> dict[str, Any]:
    """Current stock position of one lot at one location, enriched."""
    row = stock_row(conn, lot_id, location_id)
    lot = lot_row(conn, lot_id)
    location = conn.execute("SELECT code FROM locations WHERE id = ?", (location_id,)).fetchone()
    qty = int(row["qty_units"]) if row is not None else 0
    reserved = int(row["reserved_units"]) if row is not None else 0
    return {
        "lot_id": lot_id,
        "lot_code": lot["lot_code"],
        "product": product_label(conn, int(lot["product_id"])),
        "location_id": location_id,
        "location_code": location["code"] if location is not None else "",
        "qty_units": qty,
        "reserved_units": reserved,
        "available_units": qty - reserved,
    }


from frostline.inventory_common_guards import _EXEMPT_LOCATION_KINDS as _EXEMPT_LOCATION_KINDS  # noqa: E402, PLC0414
from frostline.inventory_common_guards import ensure_capacity as ensure_capacity  # noqa: E402, PLC0414
from frostline.inventory_common_guards import ensure_location_writable as ensure_location_writable  # noqa: E402, PLC0414
from frostline.inventory_common_guards import (  # noqa: E402
    ensure_temperature_compatible as ensure_temperature_compatible,  # noqa: PLC0414
)
from frostline.inventory_common_ledger import apply_stock_delta as apply_stock_delta  # noqa: E402, PLC0414
from frostline.inventory_common_ledger import record_lot_audit as record_lot_audit  # noqa: E402, PLC0414
from frostline.inventory_common_ledger import record_move_pair as record_move_pair  # noqa: E402, PLC0414
from frostline.inventory_common_ledger import record_movement as record_movement  # noqa: E402, PLC0414
from frostline.inventory_common_ledger import (  # noqa: E402
    require_unused_authorization as require_unused_authorization,  # noqa: PLC0414
)
from frostline.inventory_common_ledger import stock_row as stock_row  # noqa: E402, PLC0414
