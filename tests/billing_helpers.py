"""Shared seeds for the billing service suites.

Pinned to a January 2026 clock: ACME receives 100 units on Jan 1
and 40 are picked and shipped Jan 11, so January unit-days and
handling quantities are known exactly (see
:func:`seed_january_activity`).
"""

from __future__ import annotations

import sqlite3

from frostline import billing, billing_invoices
from helpers import seed_customer as _seed_customer

NOW = "2026-01-01T00:00:00Z"


def seed_customer(
    conn: sqlite3.Connection,
    code: str = "ACME",
    *,
    terms: int = 30,
    credit_limit_cents: int = 0,
    status: str = "active",
) -> int:
    """Shared factory pinned to this module's January clock."""
    return _seed_customer(
        conn, code, terms=terms, credit_limit_cents=credit_limit_cents, status=status, now=NOW
    )


def seed_lot(
    conn: sqlite3.Connection, customer_id: int, sku: str = "PEAS", lot_code: str = "L1"
) -> int:
    product = conn.execute(
        "SELECT id FROM products WHERE customer_id = ? AND sku = ?", (customer_id, sku)
    ).fetchone()
    if product is None:
        cursor = conn.execute(
            "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, ?, ?, ?)",
            (customer_id, sku, sku.title(), NOW),
        )
        product_id = int(cursor.lastrowid or 0)
    else:
        product_id = int(product["id"])
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, ?, ?)",
        (product_id, lot_code, NOW),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_movement(conn: sqlite3.Connection, lot_id: int, kind: str, qty: int, day: str) -> None:
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
        (kind, lot_id, qty, f"{day}T08:00:00Z"),
    )
    conn.commit()


def seed_order(
    conn: sqlite3.Connection,
    customer_id: int,
    reference: str,
    shipped_day: str,
    status: str = "shipped",
) -> None:
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (customer_id, reference, status, f"{shipped_day}T10:00:00Z", NOW),
    )
    conn.commit()


def make_card(conn: sqlite3.Connection, **overrides: object) -> dict:
    params: dict = {
        "name": "Standard 2026",
        "effective_from": "2026-01-01",
        "storage_cents_per_unit_day": 10,
        "receiving_cents_per_unit": 50,
        "picking_cents_per_unit": 30,
        "shipping_cents_per_order": 500,
        "min_charge_cents": 0,
        "tax_rate_bps": 1000,
    }
    params.update(overrides)
    return billing.create_rate_card(conn, **params)


def seed_january_activity(conn: sqlite3.Connection) -> int:
    """ACME receives 100 units on Jan 1; 40 are picked and shipped Jan 11.

    Units leave storage at pick time; the ship row is the
    staging-to-carrier leg and must not decrement again, so the
    reconstructed balance from Jan 11 is 60 and January unit-days are
    10*100 + 21*60 = 2260. Receiving 100, picking 40, one shipped order.
    """
    customer_id = seed_customer(conn)
    lot_id = seed_lot(conn, customer_id)
    seed_movement(conn, lot_id, "receive", 100, "2026-01-01")
    seed_movement(conn, lot_id, "pick", -40, "2026-01-11")
    seed_movement(conn, lot_id, "ship", -40, "2026-01-11")
    seed_order(conn, customer_id, "ORD-1", "2026-01-11")
    return customer_id


# -- rate cards ------------------------------------------------------


def january_invoice(conn: sqlite3.Connection) -> dict:
    seed_january_activity(conn)
    make_card(conn)
    return billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-31"
    )


def issued_invoice(
    conn: sqlite3.Connection,
    code: str,
    *,
    due: str,
    total: int = 10000,
    paid: int = 0,
    status: str = "issued",
) -> str:
    customer_id = seed_customer(conn, code)
    number = f"INV-2026-{customer_id:04d}"
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, issued_at, due_at, "
        "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
        "VALUES (?, ?, ?, '2026-01-01T00:00:00Z', ?, ?, 0, ?, ?, ?)",
        (customer_id, number, status, due, total, total, paid, NOW),
    )
    conn.commit()
    return number
