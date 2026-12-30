"""Workday screen ship step: carrier and tracking recorded on screen.

The workday walkthrough ships ORD-4001 with carrier ColdHaul and
tracking CH-5520, but the packed order page offered only a bare
**Ship** button, so the operator had nowhere to type the tracking
number the driver handed them and the shipped order carried none.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import orders, webui, webui_pages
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
    location = seed_location(connection, chamber)
    customer = seed_customer(connection)
    product = seed_product(connection, customer)
    lot = seed_lot(connection, product, "LOT-1", expiry_date="2027-06-30")
    seed_stock_row(connection, lot_id=lot, location_id=location, qty=120)
    orders.create_order(
        connection,
        customer_code="ACME",
        reference="ORD-1",
        lines=[("SKU-1", 10)],
        carrier="ColdHaul",
        actor="sam",
    )
    orders.confirm_order(connection, "ORD-1", actor="sam")
    for entry in pick_list(connection, "ORD-1"):
        pick_allocation(connection, "ORD-1", allocation_id=int(entry["allocation_id"]), actor="sam")
    pack_order(connection, "ORD-1", actor="sam")
    try:
        yield connection
    finally:
        connection.close()


def test_packed_order_page_asks_for_tracking(conn: sqlite3.Connection) -> None:
    page = webui_pages.order_page(order=orders.get_order(conn, "ORD-1"))
    assert "name='tracking'" in page
    assert "Tracking number" in page


def test_ship_from_screen_records_carrier_and_tracking(
    conn: sqlite3.Connection,
) -> None:
    message = webui._order_action(
        conn,
        {
            "reference": "ORD-1",
            "action": "ship",
            "carrier": "ColdHaul",
            "tracking": "CH-5520",
        },
        "sam",
    )
    assert "shipped" in message
    order = orders.get_order(conn, "ORD-1")
    assert order["status"] == "shipped"
    assert order["carrier"] == "ColdHaul"
    assert order["tracking"] == "CH-5520"
    page = webui_pages.order_page(order=order)
    assert "CH-5520" in page
