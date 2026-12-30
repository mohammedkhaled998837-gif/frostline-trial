"""Orders-file check lists every problem in a row in one pass.

The workday orders file has a blank quantity and a ship date typed
day/month/year on the same row. Checking must name both at once, so
the operator fixes the file once instead of discovering the second
mistake on the next check.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui_orders_import
from helpers import seed_customer, seed_product

FAULTY_ORDERS = (
    "reference,customer_code,sku,qty,requested_ship_at,carrier,note\n"
    "ORD-1,ACME,SKU-1,10,2026-12-29T14:00:00Z,ColdHaul,\n"
    "ORD-2,ACME,SKU-1,,29/12/2026,ColdHaul,\n"
)


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db_module.connect(tmp_path / "frostline.db")
    customer = seed_customer(connection)
    seed_product(connection, customer)
    try:
        yield connection
    finally:
        connection.close()


def test_check_names_blank_qty_and_bad_ship_date_together(
    conn: sqlite3.Connection,
) -> None:
    body = webui_orders_import.handle_orders_import(conn, {"csv_text": FAULTY_ORDERS}, actor="sam")
    assert "Check only: nothing was created" in body
    assert "qty must be a whole number" in body
    assert "29/12/2026" in body
    assert "2 problem(s) found" in body
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_check_names_exact_duplicate_order_line(
    conn: sqlite3.Connection,
) -> None:
    text = "reference,customer_code,sku,qty\nORD-4001,ACME,SKU-1,100\nORD-4001,ACME,SKU-1,100\n"
    body = webui_orders_import.handle_orders_import(conn, {"csv_text": text}, actor="sam")
    assert "duplicate" in body.lower()
    assert "row 3" in body
    assert "1 problem(s) found" in body
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    applied = webui_orders_import.handle_orders_import(
        conn, {"csv_text": text, "apply": "1"}, actor="sam"
    )
    assert "duplicate" in applied.lower()
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
