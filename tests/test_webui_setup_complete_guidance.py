"""Workday setup finish: the screen must point at the delivery file page.

README step 3 receives the delivery spreadsheet on **Import a file**,
but the setup-complete message sent the operator to **Receive goods**
(the typed single-delivery page), where the file cannot be imported.
And returning to **Set up** after finishing showed every step Done
with no statement that setup is complete, although the README day
says to work "until it says setup is complete".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from frostline import db as db_module
from frostline.webui_setup import handle_setup_post, setup_page
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_product,
    seed_sensor,
)


def _seeded(tmp_path: Path) -> sqlite3.Connection:
    conn = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(conn)
    seed_location(conn, chamber)
    seed_sensor(conn, chamber)
    customer = seed_customer(conn)
    seed_product(conn, customer)
    conn.commit()
    return conn


def test_setup_page_says_complete_when_every_step_done(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    handle_setup_post(
        conn,
        {
            "action": "rate_card",
            "name": "Harbour 2026",
            "customer_code": "ACME",
            "effective_from": "2026-12-01",
            "effective_to": "",
            "storage_price": "0.10",
            "receiving_price": "0.50",
            "picking_price": "0.30",
            "shipping_price": "5.00",
            "min_charge": "0",
            "tax_percent": "10",
        },
        actor="sam",
    )
    page = setup_page(conn)
    assert "Setup is complete" in page
    assert "Import a file" in page
    conn.close()


def test_price_list_message_points_at_import_page(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    page = handle_setup_post(
        conn,
        {
            "action": "rate_card",
            "name": "Harbour 2026",
            "customer_code": "ACME",
            "effective_from": "2026-12-01",
            "effective_to": "",
            "storage_price": "0.10",
            "receiving_price": "0.50",
            "picking_price": "0.30",
            "shipping_price": "5.00",
            "min_charge": "0",
            "tax_percent": "10",
        },
        actor="sam",
    )
    assert "Setup is complete" in page
    assert "Import a file" in page
    conn.close()
