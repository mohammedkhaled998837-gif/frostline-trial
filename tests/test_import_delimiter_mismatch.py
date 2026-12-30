"""Mixed delimiters must be named as a delimiter mismatch.

A file whose header uses semicolons while its rows use commas (or
the reverse) must be refused as a delimiter mismatch, not blamed
on whichever column happens to swallow the whole row. A genuine
semicolon file whose values contain commas still imports.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import interchange_orders, transfer
from frostline.errors import ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

SEED_NOW = "2026-01-01T00:00:00Z"


def seed_site(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ1", name="Freezer 1", now=SEED_NOW)
    seed_location(conn, 1, "FZ1-A01", capacity_units=100, now=SEED_NOW)
    seed_customer(conn, "ACME", name="Acme, Inc.", now=SEED_NOW)
    seed_product(conn, 1, "PEAS", name="Frozen peas", now=SEED_NOW)


def test_semicolon_header_comma_rows_names_delimiter_mismatch(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    text = (
        "customer_code;sku;lot_code;expiry_date;location_code;qty_units\n"
        "ACME,PEAS,LOT-1,2027-03-01,FZ1-A01,10\n"
    )
    with pytest.raises(ValidationError) as caught:
        transfer.import_csv(conn, "stock", text, entry_kind="opening")
    message = str(caught.value)
    assert "delimiter" in message
    assert "semicolon" in message
    assert "comma" in message
    assert "customer_code" not in message
    assert conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0] == 0


def test_comma_header_semicolon_rows_names_delimiter_mismatch(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError, match="delimiter"):
        transfer.import_csv(conn, "customers", "code,name,billing_terms_days\nACME;Acme Foods;14\n")
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_orders_semicolon_header_comma_rows_names_delimiter_mismatch(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError, match="delimiter"):
        interchange_orders.import_orders(
            conn,
            "reference;customer_code;sku;qty\nORD-1,ACME,PEAS,5\n",
            feed_format="csv",
        )


def test_semicolon_file_with_comma_inside_a_value_still_imports(
    conn: sqlite3.Connection,
) -> None:
    summary = transfer.import_csv(
        conn, "customers", "code;name;billing_terms_days\nACME;Acme, Inc.;14\n"
    )
    assert summary["created"] == 1
    assert summary["errors"] == []
    row = conn.execute("SELECT name FROM customers").fetchone()
    assert row[0] == "Acme, Inc."
