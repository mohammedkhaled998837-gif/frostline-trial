"""Shared fixtures for the deep commercial boundary tests.

The standard activity fixture mirrors test_contracts: ACME receives
100 units on Jan 1 and picks/ships 40 on Jan 11, so January storage
is 10*100 + 21*60 = 2260 unit-days and Jan 15-31 is 17*60 = 1020.
The standard detention appointment departs 35 minutes past a
08:00-10:00 window at 85 cents/minute: exactly 2975 cents.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import billing, contracts
from frostline.contracts_schema import apply_contracts_schema
from frostline.detention_billing_schema import apply_detention_billing_schema
from frostline.tax_schema import apply_tax_schema
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"
JANUARY = {"period_start": "2026-01-01", "period_end": "2026-01-31"}
DECEMBER = {"period_start": "2026-12-01", "period_end": "2026-12-31"}
JAN_UNIT_DAYS = 2260
DETENTION_CHARGE = 2975


@pytest.fixture(autouse=True)
def _commercial_schemas(conn: sqlite3.Connection) -> None:
    apply_contracts_schema(conn)
    apply_detention_billing_schema(conn)
    apply_tax_schema(conn)


def seed_activity(conn: sqlite3.Connection, code: str = "ACME", units: int = 100) -> int:
    """Receive ``units`` Jan 1; pick/ship 40% of them Jan 11."""
    customer_id = seed_customer(conn, code, now=NOW)
    product = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    lot = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (int(product.lastrowid or 0), NOW),
    )
    lot_id = int(lot.lastrowid or 0)
    picked = units * 2 // 5
    for kind, qty, day in (
        ("receive", units, "2026-01-01"),
        ("pick", -picked, "2026-01-11"),
        ("ship", -picked, "2026-01-11"),
    ):
        conn.execute(
            "INSERT INTO movements (kind, lot_id, qty_units, created_at) VALUES (?, ?, ?, ?)",
            (kind, lot_id, qty, f"{day}T08:00:00Z"),
        )
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, shipped_at, created_at) "
        "VALUES (?, ?, 'shipped', '2026-01-11T10:00:00Z', ?)",
        (customer_id, f"ORD-{code}", NOW),
    )
    conn.commit()
    return customer_id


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


def make_contract(conn: sqlite3.Connection, **overrides: object) -> dict:
    params: dict = {
        "customer_code": "ACME",
        "valid_from": "2026-01-01",
        "valid_to": "2026-12-31",
        "committed_units_per_month": 100,
        "shortfall_fee_bps": 5000,
    }
    params.update(overrides)
    return contracts.create_contract(conn, **params)


def active_tier_contract(
    conn: sqlite3.Connection,
    *,
    threshold: int,
    storage_rate: int = 8,
    **contract_overrides: object,
) -> dict:
    contract = make_contract(conn, **contract_overrides)
    contracts.add_tier(
        conn,
        contract["number"],
        min_unit_days=threshold,
        storage_cents_per_unit_day=storage_rate,
    )
    return contracts.activate_contract(conn, contract["number"])


def january_preview(conn: sqlite3.Connection) -> dict:
    return billing.preview_charges(conn, customer_code="ACME", **JANUARY)


def storage_line(preview: dict) -> dict:
    return next(line for line in preview["lines"] if line["kind"] == "storage")
