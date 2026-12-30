"""Receiving authorization numbers and opening-balance separation.

Review fix 2: every receiving carries an authorization number and a
duplicate is refused; opening balance stands on its own and is not
charged receiving fees unless the operator chooses.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from frostline import billing, inventory, transfer
from frostline.errors import ConflictError, ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

HEADER = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"
ROW = "ACME,PEAS,LOT1,2027-03-01,FZ1-A01,40\n"


def seed_site(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ1", name="Freezer 1", now="2026-01-01T00:00:00Z")
    seed_location(conn, 1, "FZ1-A01", capacity_units=500, now="2026-01-01T00:00:00Z")
    seed_customer(conn, "ACME", name="Acme Foods", now="2026-01-01T00:00:00Z")
    seed_product(conn, 1, "PEAS", name="Frozen peas", now="2026-01-01T00:00:00Z")


def stock_qty(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(SUM(qty_units), 0) FROM stock").fetchone()
    return int(row[0])


def receiving_units(conn: sqlite3.Connection) -> int:
    today = date.today().isoformat()
    handling = billing.handling_quantities(
        conn, customer_code="ACME", period_start=today, period_end=today
    )
    return int(handling["receiving_units"])


def test_stock_import_without_entry_choice_is_refused(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    with pytest.raises(ValidationError, match="entry_kind"):
        transfer.import_csv(conn, "stock", HEADER + ROW)
    assert stock_qty(conn) == 0


def test_receiving_import_needs_authorization_and_duplicate_is_refused(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    with pytest.raises(ValidationError, match="authorization"):
        transfer.import_csv(conn, "stock", HEADER + ROW, entry_kind="receiving")
    assert stock_qty(conn) == 0

    summary = transfer.import_csv(
        conn,
        "stock",
        HEADER + ROW,
        entry_kind="receiving",
        authorization_number="AUTH-100",
        actor="sam",
    )
    assert summary["created"] == 1
    assert stock_qty(conn) == 40
    movement = conn.execute("SELECT kind, reference FROM movements").fetchone()
    assert tuple(movement) == ("receive", "AUTH-100")
    assert receiving_units(conn) == 40

    # The same authorization again is a duplicate receiving, never a
    # second additive import of the same delivery.
    with pytest.raises(ConflictError, match="AUTH-100"):
        transfer.import_csv(
            conn,
            "stock",
            HEADER + ROW,
            entry_kind="receiving",
            authorization_number="auth-100",
        )
    assert stock_qty(conn) == 40


def test_opening_balance_is_separate_and_not_charged_by_default(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    summary = transfer.import_csv(conn, "stock", HEADER + ROW, entry_kind="opening")
    assert summary["created"] == 1
    movement = conn.execute("SELECT kind, reference FROM movements").fetchone()
    assert movement["kind"] == "opening"
    assert receiving_units(conn) == 0

    # A later opening file may still add opening balance; it is not a
    # receiving and carries no authorization to duplicate.
    transfer.import_csv(conn, "stock", HEADER + ROW.replace(",40", ",10"), entry_kind="opening")
    assert stock_qty(conn) == 50
    assert receiving_units(conn) == 0


def test_opening_balance_charged_only_when_operator_chooses(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    transfer.import_csv(
        conn,
        "stock",
        HEADER + ROW,
        entry_kind="opening",
        charge_receiving=True,
    )
    movement = conn.execute("SELECT kind FROM movements").fetchone()
    assert movement["kind"] == "opening"
    assert receiving_units(conn) == 40


def test_stock_add_receive_needs_authorization_reference(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    lot = inventory.create_lot(
        conn, customer_code="ACME", sku="PEAS", lot_code="LOT9", expiry_date="2027-03-01"
    )
    with pytest.raises(ValidationError, match="authorization"):
        inventory.add_stock(conn, lot_id=lot["id"], location_code="FZ1-A01", qty=5, kind="receive")
    assert stock_qty(conn) == 0

    inventory.add_stock(
        conn,
        lot_id=lot["id"],
        location_code="FZ1-A01",
        qty=5,
        kind="receive",
        reference="AUTH-200",
    )
    with pytest.raises(ConflictError, match="AUTH-200"):
        inventory.add_stock(
            conn,
            lot_id=lot["id"],
            location_code="FZ1-A01",
            qty=5,
            kind="receive",
            reference="AUTH-200",
        )
    assert stock_qty(conn) == 5


def test_stock_add_opening_is_not_charged_unless_chosen(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    lot = inventory.create_lot(
        conn, customer_code="ACME", sku="PEAS", lot_code="LOT9", expiry_date="2027-03-01"
    )
    inventory.add_stock(conn, lot_id=lot["id"], location_code="FZ1-A01", qty=5, kind="opening")
    assert receiving_units(conn) == 0
    inventory.add_stock(
        conn,
        lot_id=lot["id"],
        location_code="FZ1-A01",
        qty=7,
        kind="opening",
        charge_receiving=True,
    )
    assert receiving_units(conn) == 7


def test_movements_table_admits_opening_and_keeps_indexes(
    conn: sqlite3.Connection,
) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(movements)")}
    assert "charge_receiving" in columns
    indexes = {row["name"] for row in conn.execute("PRAGMA index_list(movements)")}
    assert {
        "idx_movements_lot",
        "idx_movements_created_kind",
        "idx_movements_day_kind",
    } <= indexes
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
