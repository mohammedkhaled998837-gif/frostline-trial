"""Billing terms and temperature class are operator choices.

Neither has a source that would justify a built-in value: payment
terms come from the customer agreement and the temperature class
from the product specification. Every door that creates a customer
or product — service, CLI, CSV import — must ask, and an update file
that omits the field keeps the stored value instead of resetting it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import catalog, transfer
from frostline.cli import main
from frostline.errors import ValidationError


def test_create_customer_without_terms_is_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="billing terms days is required"):
        catalog.create_customer(conn, code="ACME", name="Acme Foods")
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_create_customer_with_stated_terms(conn: sqlite3.Connection) -> None:
    created = catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=0)
    assert created["billing_terms_days"] == 0


def test_create_product_without_class_is_refused(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    with pytest.raises(ValidationError, match="temperature class is required"):
        catalog.create_product(conn, customer_code="ACME", sku="PEAS", name="Peas")
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0


def test_create_product_with_stated_class(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    created = catalog.create_product(
        conn, customer_code="ACME", sku="MILK", name="Milk", temp_class="chilled"
    )
    assert created["temp_class"] == "chilled"


def test_cli_customer_add_requires_terms(tmp_path: Path) -> None:
    db = str(tmp_path / "cli.db")
    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "customer", "add", "ACME", "--name", "Acme Foods"])
    assert excinfo.value.code == 2


def test_cli_product_add_requires_class(tmp_path: Path) -> None:
    db = str(tmp_path / "cli.db")
    assert (
        main(
            [
                "--db",
                db,
                "customer",
                "add",
                "ACME",
                "--name",
                "Acme Foods",
                "--terms-days",
                "14",
            ]
        )
        == 0
    )
    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "product", "add", "ACME", "PEAS", "--name", "Peas"])
    assert excinfo.value.code == 2


def test_csv_new_customer_without_terms_is_a_row_error(conn: sqlite3.Connection) -> None:
    summary = transfer.import_csv(conn, "customers", "code,name\nACME,Acme\n")
    assert summary["applied"] is False
    assert "billing_terms_days is required" in summary["errors"][0]["error"]
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_csv_update_without_terms_keeps_agreed_terms(conn: sqlite3.Connection) -> None:
    transfer.import_csv(conn, "customers", "code,name,billing_terms_days\nACME,Acme,14\n")
    summary = transfer.import_csv(conn, "customers", "code,name\nACME,Acme Renamed\n")
    assert summary["updated"] == 1
    row = conn.execute("SELECT billing_terms_days FROM customers").fetchone()
    assert row[0] == 14


def test_csv_new_product_without_class_is_a_row_error(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    summary = transfer.import_csv(conn, "products", "customer_code,sku,name\nACME,PEAS,Peas\n")
    assert summary["applied"] is False
    assert "temp_class is required" in summary["errors"][0]["error"]
    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0


def test_csv_update_without_class_keeps_stored_class(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    catalog.create_product(
        conn, customer_code="ACME", sku="MILK", name="Milk", temp_class="chilled"
    )
    summary = transfer.import_csv(conn, "products", "customer_code,sku,name\nACME,MILK,Milk 1L\n")
    assert summary["updated"] == 1
    row = conn.execute("SELECT temp_class FROM products").fetchone()
    assert row[0] == "chilled"
