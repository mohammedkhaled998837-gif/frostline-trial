"""Shared seeding and helpers for the counts test modules."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from helpers import seed_chamber, seed_customer, seed_location, seed_product, seed_stock_row

NOW = "2026-12-26T04:00:00Z"
AS_OF = date(2026, 12, 26)


def seed_warehouse(conn: sqlite3.Connection) -> None:
    """One freezer, two pick locations, one quarantine slot, two customers.

    Rows are inserted in id order (chambers 1-2, locations 1-5,
    customers 1-2, products 1-3); tests reference those ids directly.
    """
    seed_chamber(conn, "FZ-01", name="Freezer 1", now=NOW)
    seed_chamber(
        conn,
        "CH-01",
        name="Chiller 1",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=4000,
        target_milli=2000,
        now=NOW,
    )
    locations = [
        (1, "A-01-1", "pallet", 100),
        (1, "A-01-2", "pallet", 100),
        (1, "Q-01", "quarantine", 10),
        (2, "C-01-1", "shelf", 0),
        (1, "OLD-01", "pallet", 0),
    ]
    for chamber_id, code, kind, capacity in locations:
        status = "decommissioned" if code == "OLD-01" else "active"
        seed_location(
            conn, chamber_id, code, kind=kind, capacity_units=capacity, status=status, now=NOW
        )
    seed_customer(conn, "ACME", name="Acme Foods", now=NOW)
    seed_customer(conn, "BETA", name="Beta Dairy", now=NOW)
    seed_product(conn, 1, "PEAS", name="Frozen peas", now=NOW)
    seed_product(conn, 2, "PEAS", name="Beta peas", now=NOW)
    seed_product(conn, 1, "CORN", name="Sweet corn", now=NOW)


def add_lot(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    product_id: int,
    lot_code: str,
    expiry: str = "2027-06-01",
    status: str = "available",
) -> None:
    conn.execute(
        "INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (lot_id, product_id, lot_code, expiry, NOW, status, NOW),
    )
    conn.commit()


def add_stock(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    location_id: int,
    qty: int,
    reserved: int = 0,
) -> None:
    seed_stock_row(
        conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved, now=NOW
    )


def stock_qty(conn: sqlite3.Connection, lot_id: int, location_id: int) -> int:
    row = conn.execute(
        "SELECT qty_units FROM stock WHERE lot_id = ? AND location_id = ?",
        (lot_id, location_id),
    ).fetchone()
    return int(row["qty_units"]) if row is not None else 0


def lot_status(conn: sqlite3.Connection, lot_id: int) -> str:
    row = conn.execute("SELECT status FROM lots WHERE id = ?", (lot_id,)).fetchone()
    return str(row["status"])


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, product_id=1, lot_code="LOT-9")
    add_lot(conn, lot_id=2, product_id=3, lot_code="LOT-3")
    add_stock(conn, lot_id=1, location_id=1, qty=40)
    add_stock(conn, lot_id=2, location_id=1, qty=25)
    return conn
