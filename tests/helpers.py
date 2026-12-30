"""Shared raw-row seed factories for service tests.

Round-1 test modules each grew their own copy of the same prerequisite
inserts (a freezer chamber, a customer, a lot with stock) because the
modules under test could not seed through each other. The copies had
already started to drift in names and timestamps, so the common ones
live here now. Each helper inserts one row exactly as given, commits,
and returns its id; tests that need unusual state pass explicit
arguments instead of forking the helper.

Import as ``from helpers import seed_chamber`` — pytest puts the
tests directory on the import path.
"""

from __future__ import annotations

import sqlite3

NOW = "2026-12-26T00:00:00Z"


def seed_chamber(
    conn: sqlite3.Connection,
    code: str = "FZ-01",
    *,
    name: str | None = None,
    kind: str = "freezer",
    status: str = "active",
    temp_min_milli: int = -25_000,
    temp_max_milli: int = -18_000,
    target_milli: int = -21_000,
    now: str = NOW,
) -> int:
    # Fixture chambers carry operator-stated grading thresholds so
    # excursions grade under a stated site policy in tests.
    cursor = conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, severity_minor_limit_milli, severity_major_limit_milli, "
        "severity_sustained_minutes, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 2000, 5000, 240, ?, ?)",
        (
            code,
            name if name is not None else f"Chamber {code}",
            kind,
            temp_min_milli,
            temp_max_milli,
            target_milli,
            status,
            now,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_location(
    conn: sqlite3.Connection,
    chamber_id: int,
    code: str = "A-01-1",
    *,
    kind: str = "pallet",
    capacity_units: int = 0,
    status: str = "active",
    aisle: str = "",
    rack: str = "",
    level: str = "",
    position: str = "",
    now: str = NOW,
) -> int:
    cursor = conn.execute(
        "INSERT INTO locations (chamber_id, code, aisle, rack, level, position, "
        "kind, capacity_units, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (chamber_id, code, aisle, rack, level, position, kind, capacity_units, status, now),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_customer(
    conn: sqlite3.Connection,
    code: str = "ACME",
    *,
    name: str | None = None,
    terms: int = 30,
    credit_limit_cents: int = 0,
    status: str = "active",
    now: str = NOW,
) -> int:
    cursor = conn.execute(
        "INSERT INTO customers (code, name, billing_terms_days, credit_limit_cents, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            code,
            name if name is not None else f"{code} Foods",
            terms,
            credit_limit_cents,
            status,
            now,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_product(
    conn: sqlite3.Connection,
    customer_id: int,
    sku: str = "SKU-1",
    *,
    name: str | None = None,
    temp_class: str = "frozen",
    status: str = "active",
    now: str = NOW,
) -> int:
    # Fixture products carry operator-stated allowed chamber kinds.
    allowed_kinds = {
        "frozen": "freezer,blast",
        "chilled": "chiller",
        "ambient": "ambient,chiller",
    }.get(temp_class)
    cursor = conn.execute(
        "INSERT INTO products (customer_id, sku, name, temp_class, "
        "allowed_chamber_kinds, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            customer_id,
            sku,
            name if name is not None else sku.title(),
            temp_class,
            allowed_kinds,
            status,
            now,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_lot(
    conn: sqlite3.Connection,
    product_id: int,
    lot_code: str = "LOT-1",
    *,
    expiry_date: str = "",
    received_at: str = "",
    status: str = "available",
    now: str = NOW,
) -> int:
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (product_id, lot_code, expiry_date, received_at, status, now),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_stock_row(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    location_id: int,
    qty: int,
    reserved: int = 0,
    now: str = NOW,
) -> None:
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (lot_id, location_id, qty, reserved, now),
    )
    conn.commit()


def seed_sensor(
    conn: sqlite3.Connection, chamber_id: int, code: str = "S1", *, status: str = "active"
) -> int:
    cursor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, status, created_at) VALUES (?, ?, ?, ?)",
        (chamber_id, code, status, NOW),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_reading(conn: sqlite3.Connection, sensor_id: int, at: str, temp_milli: int) -> None:
    conn.execute(
        "INSERT INTO readings (sensor_id, recorded_at, temp_milli) VALUES (?, ?, ?)",
        (sensor_id, at, temp_milli),
    )
    conn.commit()


def seed_excursion(
    conn: sqlite3.Connection,
    chamber_id: int,
    sensor_id: int,
    *,
    severity: str = "critical",
    status: str = "open",
    started_at: str = "2026-12-26T11:00:00Z",
    ended_at: str = "",
    peak_milli: int = -5000,
    direction: str = "above",
    acknowledged_at: str = "",
) -> int:
    cursor = conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, ended_at, peak_milli, "
        "direction, severity, status, acknowledged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            chamber_id,
            sensor_id,
            started_at,
            ended_at,
            peak_milli,
            direction,
            severity,
            status,
            acknowledged_at,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_receipt(
    conn: sqlite3.Connection,
    customer_id: int,
    reference: str,
    *,
    status: str = "expected",
    expected_at: str = "2026-12-26T08:00:00Z",
    arrived_at: str = "",
    dock_door: str = "",
    now: str = NOW,
) -> int:
    cursor = conn.execute(
        "INSERT INTO receipts (customer_id, reference, status, expected_at, arrived_at, "
        "dock_door, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, expected_at, arrived_at, dock_door, now),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_order(
    conn: sqlite3.Connection,
    customer_id: int,
    reference: str,
    *,
    status: str = "confirmed",
    ship_at: str = "2026-12-26T09:00:00Z",
    priority: int = 0,
    created_at: str = NOW,
) -> int:
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, priority, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, ship_at, priority, created_at),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)
