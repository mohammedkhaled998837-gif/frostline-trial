"""Inventory read models: stock positions and availability.

FEFO planning and expiry risk live in
:mod:`frostline.inventory_fefo`, and movement history and ledger
verification in :mod:`frostline.inventory_ledger`; both are
re-exported here. Nothing here mutates stock.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.inventory_common import (
    customer_row,
    location_row,
    lot_dict,
    lot_row,
    product_row,
)
from frostline.render import row_to_dict
from frostline.validation import require_code, require_pagination, where_clause

_STOCK_SELECT = (
    "SELECT s.lot_id, l.lot_code, l.expiry_date, l.status AS lot_status, "
    "p.id AS product_id, p.sku, c.code AS customer_code, "
    "s.location_id, loc.code AS location_code, ch.code AS chamber_code, "
    "s.qty_units, s.reserved_units, "
    "(s.qty_units - s.reserved_units) AS available_units, s.updated_at "
    "FROM stock s "
    "JOIN lots l ON l.id = s.lot_id "
    "JOIN products p ON p.id = l.product_id "
    "JOIN customers c ON c.id = p.customer_id "
    "JOIN locations loc ON loc.id = s.location_id "
    "JOIN chambers ch ON ch.id = loc.chamber_id "
)


def list_stock(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    sku: str | None = None,
    lot_id: int | None = None,
    location_code: str | None = None,
    chamber_code: str | None = None,
    include_empty: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Stock positions across the warehouse, with optional filters.

    Empty positions (zero on hand, zero reserved) are hidden unless
    ``include_empty`` is set; they remain in the table so the ledger
    and the position history stay reconcilable.
    """
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if not include_empty:
        clauses.append("(s.qty_units > 0 OR s.reserved_units > 0)")
    if customer_code is not None:
        clauses.append("c.id = ?")
        params.append(customer_row(conn, customer_code)["id"])
    if sku is not None:
        clauses.append("p.sku = ?")
        params.append(require_code(sku, field="sku"))
    if lot_id is not None:
        lot_row(conn, lot_id)
        clauses.append("s.lot_id = ?")
        params.append(lot_id)
    if location_code is not None:
        clauses.append("loc.id = ?")
        params.append(location_row(conn, location_code)["id"])
    if chamber_code is not None:
        clauses.append("ch.code = ?")
        params.append(require_code(chamber_code, field="chamber code"))
    where = where_clause(clauses)
    rows = conn.execute(
        f"{_STOCK_SELECT} {where} "
        "ORDER BY c.code, p.sku, (l.expiry_date = ''), l.expiry_date, loc.code "
        "LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def lot_stock(conn: sqlite3.Connection, *, lot_id: int) -> list[dict[str, Any]]:
    """Every location holding a lot, including empty positions."""
    return list_stock(conn, lot_id=lot_id, include_empty=True)


def location_stock(conn: sqlite3.Connection, *, location_code: str) -> dict[str, Any]:
    """A location's capacity use and the lots stored in it."""
    location = location_row(conn, location_code)
    positions = list_stock(conn, location_code=location_code, include_empty=False)
    # Occupancy is summed in SQL: the positions list is one page, and a
    # location holding more lots than a page must not under-report.
    used = int(
        conn.execute(
            "SELECT COALESCE(SUM(qty_units), 0) FROM stock WHERE location_id = ?",
            (int(location["id"]),),
        ).fetchone()[0]
    )
    capacity = int(location["capacity_units"])
    return {
        "location_id": int(location["id"]),
        "location_code": location["code"],
        "chamber_code": location["chamber_code"],
        "kind": location["kind"],
        "status": location["status"],
        "capacity_units": capacity,
        "used_units": used,
        "free_units": capacity - used if capacity > 0 else None,
        "positions": positions,
    }


def _availability_totals(conn: sqlite3.Connection, product_id: int) -> dict[str, int]:
    row = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS on_hand, "
        "COALESCE(SUM(s.reserved_units), 0) AS reserved, "
        "COALESCE(SUM(CASE WHEN l.status = 'available' "
        "AND loc.kind NOT IN ('quarantine', 'dock') "
        "THEN s.qty_units - s.reserved_units ELSE 0 END), 0) AS available, "
        "COALESCE(SUM(CASE WHEN l.status = 'quarantine' OR loc.kind = 'quarantine' "
        "THEN s.qty_units ELSE 0 END), 0) AS quarantined "
        "FROM stock s JOIN lots l ON l.id = s.lot_id "
        "JOIN locations loc ON loc.id = s.location_id WHERE l.product_id = ?",
        (product_id,),
    ).fetchone()
    return {
        "on_hand_units": int(row["on_hand"]),
        "reserved_units": int(row["reserved"]),
        "available_units": int(row["available"]),
        "quarantined_units": int(row["quarantined"]),
    }


def product_availability(
    conn: sqlite3.Connection, *, customer_code: str, sku: str
) -> dict[str, Any]:
    """On-hand, reserved, and available totals for one product.

    Available counts only unreserved units in lots whose status is
    available; quarantined units are reported separately so they are
    visible without being promiseable.
    """
    product = product_row(conn, customer_code, sku)
    result: dict[str, Any] = {
        "customer_code": customer_row(conn, customer_code)["code"],
        "sku": product["sku"],
        "product_name": product["name"],
        "unit": product["unit"],
        "temp_class": product["temp_class"],
    }
    result.update(_availability_totals(conn, int(product["id"])))
    result["lots"] = [
        lot_dict(conn, row)
        for row in conn.execute(
            "SELECT * FROM lots WHERE product_id = ? ORDER BY (expiry_date = ''), expiry_date, id",
            (product["id"],),
        ).fetchall()
    ]
    return result


def customer_availability(conn: sqlite3.Connection, *, customer_code: str) -> dict[str, Any]:
    """Availability for every product a customer stores, plus totals."""
    customer = customer_row(conn, customer_code)
    products = conn.execute(
        "SELECT * FROM products WHERE customer_id = ? ORDER BY sku",
        (customer["id"],),
    ).fetchall()
    entries: list[dict[str, Any]] = []
    totals = {
        "on_hand_units": 0,
        "reserved_units": 0,
        "available_units": 0,
        "quarantined_units": 0,
    }
    for product in products:
        entry: dict[str, Any] = {
            "sku": product["sku"],
            "product_name": product["name"],
            "unit": product["unit"],
        }
        entry.update(_availability_totals(conn, int(product["id"])))
        for key in totals:
            totals[key] += int(entry[key])
        entries.append(entry)
    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "products": entries,
        "totals": totals,
    }


from frostline.inventory_fefo import expiry_report, plan_fefo  # noqa: E402
from frostline.inventory_ledger import (  # noqa: E402
    list_movements,
    verify_inventory,
    verify_lot,
)

__all__ = [
    "customer_availability",
    "expiry_report",
    "list_movements",
    "list_stock",
    "location_stock",
    "lot_stock",
    "plan_fefo",
    "product_availability",
    "verify_inventory",
    "verify_lot",
]
