"""Breaker-14 stops: opening file twice and lost-letter names.

An opening-balance file applied twice under the same named
reference doubled stock (13 became 26) with both runs claiming
applied; a UTF-8 customers file whose Arabic name already carried
the replacement character U+FFFD was stored silently, damaged name
and all. Both are now refused by name, with nothing written.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import transfer
from frostline.errors import ConflictError, ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

STOCK_HEADER = "customer_code,sku,lot_code,location_code,qty_units,expiry_date\n"
OPENING_ROW = "ACME,SKU-1,LOT-OPEN14,A-01-1,13,2027-08-31\n"


def seed_site(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ-01", name="Freezer 1", now="2026-01-01T00:00:00Z")
    seed_location(conn, 1, "A-01-1", capacity_units=500, now="2026-01-01T00:00:00Z")
    seed_customer(conn, "ACME", name="Acme Foods", now="2026-01-01T00:00:00Z")
    seed_product(conn, 1, "SKU-1", name="Frozen peas", now="2026-01-01T00:00:00Z")


def stock_qty(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(SUM(qty_units), 0) FROM stock").fetchone()
    return int(row[0])


def test_second_opening_import_same_reference_is_refused_by_name(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    summary = transfer.import_csv(
        conn,
        "stock",
        STOCK_HEADER + OPENING_ROW,
        entry_kind="opening",
        authorization_number="OPEN14",
    )
    assert summary["applied"] is True
    assert stock_qty(conn) == 13

    # The identical file under the same reference again (typed in
    # lower case, as an operator might) must not double the stock.
    with pytest.raises(ConflictError, match="OPEN14"):
        transfer.import_csv(
            conn,
            "stock",
            STOCK_HEADER + OPENING_ROW,
            entry_kind="opening",
            authorization_number="open14",
        )
    assert stock_qty(conn) == 13
    movements = conn.execute("SELECT COUNT(*) FROM movements WHERE kind = 'opening'").fetchone()[0]
    assert movements == 1


def test_opening_import_under_a_new_reference_still_applies(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    transfer.import_csv(
        conn,
        "stock",
        STOCK_HEADER + OPENING_ROW,
        entry_kind="opening",
        authorization_number="OPEN14",
    )
    # A different opening file carries its own reference and applies.
    summary = transfer.import_csv(
        conn,
        "stock",
        STOCK_HEADER + OPENING_ROW.replace(",13,", ",7,"),
        entry_kind="opening",
        authorization_number="OPEN15",
    )
    assert summary["applied"] is True
    assert stock_qty(conn) == 20


CUSTOMERS_HEADER = "code,name,billing_terms_days\n"


def test_replacement_character_in_arabic_name_is_refused_by_line_and_field(
    conn: sqlite3.Connection,
) -> None:
    # Letters were lost before this file was saved; the damaged name
    # must be named, never stored as if it were the customer's name.
    text = CUSTOMERS_HEADER + "REPL14,شركة � للتبريد,17\n"
    with pytest.raises(ValidationError) as caught:
        transfer.import_csv(conn, "customers", text)
    message = str(caught.value)
    assert "line 2" in message
    assert "'name'" in message
    assert "Nothing was imported" in message
    row = conn.execute("SELECT COUNT(*) FROM customers WHERE code = 'REPL14'").fetchone()
    assert row[0] == 0


def test_replacement_character_anywhere_refuses_the_whole_file(
    conn: sqlite3.Connection,
) -> None:
    # The good row above the damaged one must not land either: the
    # operator fixes the file and imports it whole.
    text = CUSTOMERS_HEADER + "GOOD14,شركة التبريد الحديثة,17\n" + "REPL14,شركة � للتبريد,17\n"
    with pytest.raises(ValidationError, match="line 3"):
        transfer.import_csv(conn, "customers", text, skip_errors=True)
    codes = [row[0] for row in conn.execute("SELECT code FROM customers")]
    assert "GOOD14" not in codes
    assert "REPL14" not in codes


def test_legit_arabic_name_is_stored_character_exact(
    conn: sqlite3.Connection,
) -> None:
    text = CUSTOMERS_HEADER + "CTL14,شركة التبريد الحديثة,17\n"
    summary = transfer.import_csv(conn, "customers", text)
    assert summary["applied"] is True
    row = conn.execute(
        "SELECT name, billing_terms_days FROM customers WHERE code = 'CTL14'"
    ).fetchone()
    assert row["name"] == "شركة التبريد الحديثة"
    assert row["billing_terms_days"] == 17
