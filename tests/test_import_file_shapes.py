"""Ordinary spreadsheet files as operators actually save them.

A Windows-1256 file (the Arabic Excel default) must never lose
characters silently, a semicolon-separated file must be read, a
file where every row is wrong must not claim it was applied, and
blank temperature-class / payment-days cells are row errors with
line numbers, never guessed values.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import catalog, interchange_orders, transfer, webui
from frostline.errors import ValidationError

ARABIC_CUSTOMERS = "code,name,billing_terms_days\nNILE,ألبان النيل,14\n"


def _multipart(csv_bytes: bytes) -> tuple[bytes, str]:
    boundary = "----frostline-test"
    body = (
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="entity"\r\n\r\n'
            "customers\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="csv_file"; filename="customers.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        + csv_bytes
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return body, f"multipart/form-data; boundary={boundary}"


def test_screen_upload_windows1256_is_refused_not_mangled() -> None:
    body, content_type = _multipart(ARABIC_CUSTOMERS.encode("cp1256"))
    with pytest.raises(ValidationError, match="UTF-8"):
        webui._parse_multipart(body, content_type)


def test_screen_upload_utf8_arabic_still_reads() -> None:
    body, content_type = _multipart(ARABIC_CUSTOMERS.encode("utf-8"))
    form = webui._parse_multipart(body, content_type)
    assert "ألبان النيل" in form["csv_text"]


def test_import_file_windows1256_is_refused_clearly(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    source = tmp_path / "customers.csv"
    source.write_bytes(ARABIC_CUSTOMERS.encode("cp1256"))
    with pytest.raises(ValidationError, match="UTF-8"):
        transfer.import_file(conn, "customers", source)
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_orders_file_windows1256_is_refused_clearly(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    source = tmp_path / "orders.csv"
    source.write_bytes(
        "reference,customer_code,sku,qty,note\nORD-1,NILE,PEAS,5,تسليم صباحي\n".encode("cp1256")
    )
    with pytest.raises(ValidationError, match="UTF-8"):
        interchange_orders.import_orders_file(conn, source)


def test_all_wrong_file_is_not_applied(conn: sqlite3.Connection) -> None:
    summary = transfer.import_csv(
        conn,
        "customers",
        "code,name,billing_terms_days\n,No code,14\nACME,Acme,thirty\n",
        skip_errors=True,
    )
    assert summary["created"] == 0
    assert summary["errors"]
    assert summary["applied"] is False


def test_semicolon_customers_file_is_read(conn: sqlite3.Connection) -> None:
    summary = transfer.import_csv(
        conn, "customers", "code;name;billing_terms_days\nACME;Acme Foods;14\n"
    )
    assert summary["created"] == 1
    assert summary["errors"] == []
    row = conn.execute("SELECT name, billing_terms_days FROM customers").fetchone()
    assert tuple(row) == ("Acme Foods", 14)


def test_semicolon_orders_file_is_read(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    catalog.create_product(conn, customer_code="ACME", sku="PEAS", name="Peas", temp_class="frozen")
    summary = interchange_orders.import_orders(
        conn,
        "reference;customer_code;sku;qty\nORD-1;ACME;PEAS;5\n",
        feed_format="csv",
        actor="sam",
    )
    assert summary["created"] == ["ORD-1"]
    assert summary["errors"] == []


def test_blank_payment_days_cell_is_a_row_error(conn: sqlite3.Connection) -> None:
    summary = transfer.import_csv(
        conn, "customers", "code,name,billing_terms_days\nACME,Acme,\n", skip_errors=True
    )
    assert summary["created"] == 0
    assert summary["errors"][0]["row"] == 2
    assert "billing_terms_days is required" in summary["errors"][0]["error"]


def test_blank_temp_class_cell_is_a_row_error(conn: sqlite3.Connection) -> None:
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=14)
    summary = transfer.import_csv(
        conn,
        "products",
        "customer_code,sku,name,temp_class\nACME,PEAS,Peas,\n",
        skip_errors=True,
    )
    assert summary["created"] == 0
    assert summary["errors"][0]["row"] == 2
    assert "temp_class is required" in summary["errors"][0]["error"]
