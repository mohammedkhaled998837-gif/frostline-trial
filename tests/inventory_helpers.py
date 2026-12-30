"""Shared seed fixture and builders for the inventory service tests."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from frostline import inventory

TODAY = date(2026, 12, 26)


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, status, created_at) VALUES
            (1, 'FZ-01', 'Freezer 1', 'freezer', -25000, -18000, -21000, 'active', 't'),
            (2, 'CH-01', 'Chiller 1', 'chiller', 0, 5000, 2000, 'active', 't'),
            (3, 'AM-01', 'Ambient 1', 'ambient', 10000, 25000, 18000, 'active', 't'),
            (4, 'FZ-MNT', 'Freezer under repair', 'freezer', -25000, -18000, -21000,
                'maintenance', 't');
        INSERT INTO locations (id, chamber_id, code, kind, capacity_units, status,
            created_at) VALUES
            (1, 1, 'FZ-A01', 'pallet', 100, 'active', 't'),
            (2, 1, 'FZ-A02', 'pallet', 10, 'active', 't'),
            (3, 1, 'FZ-BLK', 'pallet', 50, 'blocked', 't'),
            (4, 2, 'CH-A01', 'pallet', 100, 'active', 't'),
            (5, 3, 'AM-A01', 'pallet', 100, 'active', 't'),
            (6, 3, 'DOCK-1', 'dock', 0, 'active', 't'),
            (7, 1, 'Q-01', 'quarantine', 0, 'active', 't'),
            (8, 4, 'FZ-M01', 'pallet', 100, 'active', 't');
        INSERT INTO customers (id, code, name, created_at) VALUES
            (1, 'ACME', 'Acme Foods', 't'),
            (2, 'BETA', 'Beta Dairy', 't');
        INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
            allowed_chamber_kinds, status, created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 'freezer,blast', 'active', 't'),
            (2, 1, 'MILK', 'Chilled milk', 'crate', 'chilled', 'chiller', 'active', 't'),
            (3, 2, 'PEAS', 'Beta peas', 'case', 'frozen', 'freezer,blast', 'active', 't'),
            (4, 1, 'OLD', 'Discontinued line', 'case', 'frozen', 'freezer,blast',
             'discontinued', 't');
        """
    )
    conn.commit()
    return conn


def make_lot(
    conn: sqlite3.Connection,
    lot_code: str = "LOT-1",
    *,
    expiry: str = "2027-06-01",
    received: str = "2026-12-01",
    sku: str = "PEAS",
    customer: str = "ACME",
) -> dict:
    return inventory.create_lot(
        conn,
        customer_code=customer,
        sku=sku,
        lot_code=lot_code,
        expiry_date=expiry,
        received_at=received,
    )
