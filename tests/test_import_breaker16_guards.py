"""Breaker-16 stop: double-encoded Arabic name stored garbled.

A customers file whose Arabic name had been through the classic
Excel/legacy mojibake -- UTF-8 bytes misread as Windows-1252 and
re-saved, ``Ø§Ù„Ù†ÙŠÙ„`` for ``النيل`` -- imported
with zero problems and the garbled name on file. It is now refused
by line and field, with nothing written, while genuine Arabic,
mixed Arabic/digits, and Latin names carrying ``Ø`` store exact.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import interchange, transfer
from frostline.errors import ValidationError

CUSTOMERS_HEADER = "code,name,billing_terms_days\n"
MOJIBAKE_NAME = "شركة النيل للتبريد".encode().decode("cp1252")


def customer_codes(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT code FROM customers")]


def test_double_encoded_arabic_name_is_refused_by_line_and_field(
    conn: sqlite3.Connection,
) -> None:
    text = CUSTOMERS_HEADER + f"MOJI16,{MOJIBAKE_NAME},17\n"
    with pytest.raises(ValidationError) as caught:
        transfer.import_csv(conn, "customers", text)
    message = str(caught.value)
    assert "line 2" in message
    assert "'name'" in message
    assert "double encoding" in message
    assert "Nothing was imported" in message
    assert "MOJI16" not in customer_codes(conn)


def test_double_encoded_anywhere_refuses_the_whole_file(
    conn: sqlite3.Connection,
) -> None:
    # The good row above the garbled one must not land either, even
    # with skip_errors: the operator fixes the file and imports it
    # whole.
    text = CUSTOMERS_HEADER + "GOOD16,شركة التبريد الحديثة,17\n" + f"MOJI16,{MOJIBAKE_NAME},17\n"
    with pytest.raises(ValidationError, match="line 3"):
        transfer.import_csv(conn, "customers", text, skip_errors=True)
    assert "GOOD16" not in customer_codes(conn)
    assert "MOJI16" not in customer_codes(conn)


def test_latin1_flavoured_mojibake_is_refused_too(
    conn: sqlite3.Connection,
) -> None:
    # Misread as Latin-1 instead of Windows-1252, the continuation
    # bytes land in the U+0080-U+00BF range; same garbled name.
    name = "شركة النيل".encode().decode("latin-1")
    text = CUSTOMERS_HEADER + f"MOJI16,{name},17\n"
    with pytest.raises(ValidationError, match="double encoding"):
        transfer.import_csv(conn, "customers", text)
    assert "MOJI16" not in customer_codes(conn)


def test_legit_names_are_stored_character_exact(
    conn: sqlite3.Connection,
) -> None:
    text = CUSTOMERS_HEADER + "CTL16,مخزن ١٦ الشمالي B16,17\n" + "OST16,Østergaard & Søn Café,30\n"
    summary = transfer.import_csv(conn, "customers", text)
    assert summary["applied"] is True
    names = {row["code"]: row["name"] for row in conn.execute("SELECT code, name FROM customers")}
    assert names["CTL16"] == "مخزن ١٦ الشمالي B16"
    assert names["OST16"] == "Østergaard & Søn Café"


def test_double_encoded_order_note_is_refused(
    conn: sqlite3.Connection,
) -> None:
    feed = f"reference,customer_code,sku,qty,note\nORD-MOJI16,ACME,SKU-1,3,{MOJIBAKE_NAME}\n"
    with pytest.raises(ValidationError) as caught:
        interchange.import_orders(conn, feed, feed_format="csv")
    message = str(caught.value)
    assert "line 2" in message
    assert "'note'" in message
    count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    assert count == 0
