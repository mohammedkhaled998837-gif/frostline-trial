"""Blank expiry cells must be noticed, not silently accepted.

A blank ``expiry_date`` cell is allowed (undated lots are a real
design), but the import summary must warn how many lots landed
without a date so an accidental blank is spotted on the check,
before the file is applied.
"""

from __future__ import annotations

import sqlite3

from frostline import transfer, webui_pages
from helpers import seed_chamber, seed_customer, seed_location, seed_product

SEED_NOW = "2026-01-01T00:00:00Z"
STOCK_HEADER = "customer_code,sku,lot_code,expiry_date,location_code,qty_units\n"


def seed_site(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, "FZ1", name="Freezer 1", now=SEED_NOW)
    seed_location(conn, 1, "FZ1-A01", capacity_units=100, now=SEED_NOW)
    seed_customer(conn, "ACME", name="Acme, Inc.", now=SEED_NOW)
    seed_product(conn, 1, "PEAS", name="Frozen peas", now=SEED_NOW)


def test_blank_expiry_summary_warns_how_many_lots_are_undated(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    text = STOCK_HEADER + (
        "ACME,PEAS,LOT-1,,FZ1-A01,10\n"
        "ACME,PEAS,LOT-2,,FZ1-A01,5\n"
        "ACME,PEAS,LOT-3,2027-03-01,FZ1-A01,7\n"
    )
    summary = transfer.import_csv(conn, "stock", text, entry_kind="opening")
    assert summary["applied"] is True
    assert summary["created"] == 3
    assert summary["undated_lots"] == 2
    assert any(
        "2 lot(s)" in warning and "without an expiry date" in warning
        for warning in summary["warnings"]
    )
    # The undated design itself stays: the lots really have no date.
    undated = conn.execute("SELECT COUNT(*) FROM lots WHERE expiry_date = ''").fetchone()[0]
    assert undated == 2


def test_blank_expiry_warning_shows_on_check_and_on_screen(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    text = STOCK_HEADER + "ACME,PEAS,LOT-1,,FZ1-A01,10\n"
    checked = transfer.import_csv(
        conn, "stock", text, entry_kind="opening", dry_run=True, skip_errors=True
    )
    assert checked["undated_lots"] == 1
    assert checked["warnings"]
    page = webui_pages.import_page(entities=transfer.IMPORT_ENTITIES, summary=checked)
    assert "without an expiry date" in page


def test_dated_stock_import_has_no_undated_warning(conn: sqlite3.Connection) -> None:
    seed_site(conn)
    text = STOCK_HEADER + "ACME,PEAS,LOT-1,2027-03-01,FZ1-A01,10\n"
    summary = transfer.import_csv(conn, "stock", text, entry_kind="opening")
    assert summary["applied"] is True
    assert summary["undated_lots"] == 0
    assert summary["warnings"] == []


def test_rolled_back_stock_import_does_not_warn_about_undated_lots(
    conn: sqlite3.Connection,
) -> None:
    seed_site(conn)
    text = STOCK_HEADER + ("ACME,PEAS,LOT-1,,FZ1-A01,10\nACME,PEAS,LOT-2,2027-03-01,NOPE,5\n")
    summary = transfer.import_csv(conn, "stock", text, entry_kind="opening")
    assert summary["applied"] is False
    assert summary["errors"]
    assert summary["undated_lots"] == 0
    assert summary["warnings"] == []
    assert conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0] == 0
