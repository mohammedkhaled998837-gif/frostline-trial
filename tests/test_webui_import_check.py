"""Workday screen check: checking a faulty file lists every problem."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui, webui_pages
from frostline.errors import ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

FAULTY = """customer_code,sku,lot_code,location_code,qty_units,expiry_date
HARBOUR,SALMON-5KG,LOT-2606,A-01-1,120,2027-06-30
HARBOUR,SALMON-5KG,LOT-2603,A-01-2,80,31/03/2027
HARBOUR,PEAS-10KG,LOT-P114,A-01-1,,2027-11-15
HARBOUR,SALMON-5KG,LOT-2606,A-01-1,120,2027-06-30
"""


def test_check_lists_every_problem_and_applies_nothing(tmp_path: Path) -> None:
    conn: sqlite3.Connection = db_module.connect(tmp_path / "warehouse.db")
    try:
        chamber = seed_chamber(conn)
        seed_location(conn, chamber, "A-01-1")
        seed_location(conn, chamber, "A-01-2")
        customer = seed_customer(conn, "HARBOUR")
        seed_product(conn, customer, "SALMON-5KG")
        seed_product(conn, customer, "PEAS-10KG")
        conn.commit()
        form = {
            "entity": "stock",
            "csv_text": FAULTY,
            "entry_kind": "opening",
            "reference": "OPEN-2606",
        }
        summary = webui._import(conn, form, "sam")
        rows = [entry["row"] for entry in summary["errors"]]
        assert rows == [3, 4, 5]
        assert summary["applied"] is False
        assert summary["entry_kind"] == "opening"
        lots = conn.execute("SELECT COUNT(*) FROM lots").fetchone()[0]
        assert lots == 0
        # A stock file that does not say what it is is refused,
        # never guessed as opening balance or a delivery.
        with pytest.raises(ValidationError, match="entry_kind is required"):
            webui._import(conn, {"entity": "stock", "csv_text": FAULTY}, "sam")
    finally:
        conn.close()


def test_import_page_asks_stock_entry_fields() -> None:
    html = webui_pages.import_page(entities=("stock",))
    assert "name='entry_kind'" in html
    assert "value='receiving'" in html and "value='opening'" in html
    assert "name='reference'" in html
    assert "name='charge_receiving'" in html
    # No silent default: the first choice is an empty prompt.
    assert "<option value=''>Choose for a stock file</option>" in html
