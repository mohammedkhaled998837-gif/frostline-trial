"""Walk-19 screen frictions: blank expiry, quarantine visibility, ship.

Typed Receive accepted a blank expiry silently while Import-a-file
warns about undated lots; quarantined damaged units were invisible
on Today after the confirmation message; Ship accepted a blank
tracking number and the shipped order page then showed neither
carrier nor tracking.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import orders, webui, webui_pages
from frostline.errors import ValidationError
from frostline.orders_fulfilment import pick_list
from frostline.orders_picking import pick_allocation
from frostline.orders_shipping import pack_order
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(connection)
    seed_location(connection, chamber)
    customer = seed_customer(connection)
    seed_product(connection, customer)
    try:
        yield connection
    finally:
        connection.close()


def _receive_form(**overrides: str) -> dict[str, str]:
    form = {
        "reference": "DEL-1",
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-P114",
        "expiry_date": "",
        "expected_qty": "60",
        "qty": "60",
        "damaged_qty": "0",
        "location_code": "A-01-1",
    }
    form.update(overrides)
    return form


def test_typed_receive_blank_expiry_warns(conn: sqlite3.Connection) -> None:
    message = webui._receive(conn, _receive_form(), "sam")
    assert "60 good units put away" in message
    assert "lot LOT-P114 was recorded with no expiry date" in message
    assert "left blank on purpose" in message


def test_typed_receive_with_expiry_does_not_warn(conn: sqlite3.Connection) -> None:
    message = webui._receive(conn, _receive_form(expiry_date="2027-06-30"), "sam")
    assert "60 good units put away" in message
    assert "no expiry date" not in message


def _packed_order(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn, "FZ-02")
    location = seed_location(conn, chamber, "A-02-1")
    product_id = int(conn.execute("SELECT id FROM products WHERE sku = 'SKU-1'").fetchone()[0])
    lot = seed_lot(conn, product_id, "LOT-SHIP", expiry_date="2027-06-30")
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=20)
    orders.create_order(
        conn,
        customer_code="ACME",
        reference="ORD-SHIP",
        lines=[("SKU-1", 5)],
        actor="sam",
    )
    orders.confirm_order(conn, "ORD-SHIP", actor="sam")
    for entry in pick_list(conn, "ORD-SHIP"):
        pick_allocation(conn, "ORD-SHIP", allocation_id=int(entry["allocation_id"]), actor="sam")
    pack_order(conn, "ORD-SHIP", actor="sam")


def test_ship_blank_tracking_refused_and_nothing_shipped(
    conn: sqlite3.Connection,
) -> None:
    _packed_order(conn)
    with pytest.raises(ValidationError, match="tracking number"):
        webui._order_action(
            conn,
            {
                "reference": "ORD-SHIP",
                "action": "ship",
                "carrier": "ColdHaul",
                "tracking": "  ",
            },
            "sam",
        )
    assert orders.get_order(conn, "ORD-SHIP")["status"] == "packed"


def test_ship_blank_carrier_refused(conn: sqlite3.Connection) -> None:
    _packed_order(conn)
    with pytest.raises(ValidationError, match="without a carrier"):
        webui._order_action(
            conn,
            {
                "reference": "ORD-SHIP",
                "action": "ship",
                "carrier": "",
                "tracking": "CH-5520",
            },
            "sam",
        )
    assert orders.get_order(conn, "ORD-SHIP")["status"] == "packed"


def test_shipped_order_page_shows_carrier_and_tracking(
    conn: sqlite3.Connection,
) -> None:
    _packed_order(conn)
    message = webui._order_action(
        conn,
        {
            "reference": "ORD-SHIP",
            "action": "ship",
            "carrier": "ColdHaul",
            "tracking": "CH-5520",
        },
        "sam",
    )
    assert "ColdHaul" in message and "CH-5520" in message
    page = webui_pages.order_page(order=orders.get_order(conn, "ORD-SHIP"))
    assert "Carrier ColdHaul" in page
    assert "CH-5520" in page


def test_today_shows_quarantined_damaged_count(conn: sqlite3.Connection) -> None:
    message = webui._receive(
        conn,
        _receive_form(
            reference="DEL-DMG",
            lot_code="LOT-2606",
            expiry_date="2027-06-30",
            expected_qty="120",
            qty="115",
            damaged_qty="5",
            damage_reason="crushed corner",
        ),
        "sam",
    )
    assert "5 damaged units quarantined" in message
    body = webui._dashboard_body(conn)
    assert "Quarantined damaged units (5)" in body
    assert "LOT-2606" in body
    assert "<td>5</td>" in body
    assert "never" in body and "allocated to orders" in body
    # Available stock stays the 115 good units only.
    assert "<td>115</td>" in body


def test_shipped_page_names_missing_tracking() -> None:
    page = webui_pages.order_page(
        order={
            "reference": "ORD-OLD",
            "customer_code": "ACME",
            "status": "shipped",
            "carrier": "ColdHaul",
            "tracking": "",
            "lines": [],
        }
    )
    assert "Carrier ColdHaul" in page
    assert "tracking <strong>not recorded</strong>" in page
