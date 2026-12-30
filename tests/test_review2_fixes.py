"""Reviewer findings: duplicate receiving file, order buttons, check wording."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui, webui_pages
from frostline.errors import ConflictError
from helpers import seed_chamber, seed_customer, seed_location, seed_product

RECEIVING = """customer_code,sku,lot_code,location_code,qty_units,expiry_date
HARBOUR,SALMON-5KG,LOT-2606,A-01-1,120,2027-06-30
"""


def _seeded(tmp_path: Path) -> sqlite3.Connection:
    conn: sqlite3.Connection = db_module.connect(tmp_path / "warehouse.db")
    chamber = seed_chamber(conn)
    seed_location(conn, chamber, "A-01-1")
    customer = seed_customer(conn, "HARBOUR")
    seed_product(conn, customer, "SALMON-5KG")
    conn.commit()
    return conn


def test_same_receiving_file_twice_rejected_by_authorization(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    try:
        form = {
            "entity": "stock",
            "csv_text": RECEIVING,
            "apply": "1",
            "entry_kind": "receiving",
            "reference": "DN-1001",
        }
        first = webui._import(conn, form, "sam")
        assert first["applied"] is True
        with pytest.raises(ConflictError, match="DN-1001"):
            webui._import(conn, form, "sam")
        qty = conn.execute("SELECT SUM(qty_units) FROM stock").fetchone()[0]
        assert qty == 120
    finally:
        conn.close()


def test_order_buttons_only_for_state() -> None:
    order = {"reference": "O-1", "customer_code": "HARBOUR", "status": "draft", "lines": []}
    html = webui_pages.order_page(order=order)
    assert "Confirm and reserve" in html
    assert ">Pack<" not in html and ">Ship<" not in html
    order["status"] = "shipped"
    html = webui_pages.order_page(order=order)
    assert "Confirm and reserve" not in html and ">Ship<" not in html


def test_check_mode_wording_says_nothing_created() -> None:
    summary = {
        "entity": "stock",
        "total_rows": 1,
        "created": 1,
        "updated": 0,
        "skipped": 0,
        "errors": [],
        "applied": False,
        "dry_run": True,
    }
    html = webui_pages.import_page(entities=("stock",), summary=summary)
    assert "1 created" not in html
    assert "nothing was created" in html.lower() or "check only" in html.lower()


def test_screen_module_import_is_fast() -> None:
    start = time.perf_counter()
    __import__("frostline.webui")
    assert time.perf_counter() - start < 5
