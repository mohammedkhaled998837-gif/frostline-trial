"""Cancel-order screen handler: state-appropriate button, FEFO release.

Direct handler calls against a real temporary database, the same
calls the parent routing makes for the order page cancel form.
Before this module the screen offered confirm/pick/pack/ship only,
so a customer who changed their mind could not be cancelled without
the command line and the reserved lots stayed held.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import orders, webui_orders_cancel
from frostline.errors import FrostlineError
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
    early = seed_lot(connection, product, "LOT-EARLY", expiry_date="2027-03-31")
    late = seed_lot(connection, product, "LOT-LATE", expiry_date="2027-06-30")
    seed_stock_row(connection, lot_id=early, location_id=location, qty=80)
    seed_stock_row(connection, lot_id=late, location_id=location, qty=120)
    try:
        yield connection
    finally:
        connection.close()


def _reserved(conn: sqlite3.Connection) -> list[int]:
    return [
        int(row[0])
        for row in conn.execute(
            "SELECT s.reserved_units FROM stock s JOIN lots l ON l.id = s.lot_id "
            "ORDER BY l.expiry_date"
        )
    ]


def _status(conn: sqlite3.Connection, reference: str) -> str:
    row = conn.execute("SELECT status FROM orders WHERE reference = ?", (reference,)).fetchone()
    return str(row[0])


def _confirmed_order(conn: sqlite3.Connection, reference: str = "ORD-1", qty: int = 100) -> None:
    orders.create_order(
        conn,
        customer_code="ACME",
        reference=reference,
        lines=[("SKU-1", qty)],
        actor="sam",
    )
    orders.confirm_order(conn, reference, actor="sam")


def test_button_only_for_draft_and_confirmed() -> None:
    assert webui_orders_cancel.cancellable_states() == ("draft", "confirmed")
    for status in ("draft", "confirmed"):
        html = webui_orders_cancel.button_html({"reference": "ORD-1", "status": status})
        assert "Cancel order" in html
        assert "name='reference' value='ORD-1'" in html
        assert "action='/order/cancel'" in html
    for status in ("picking", "packed", "shipped", "delivered", "cancelled"):
        assert webui_orders_cancel.button_html({"reference": "ORD-1", "status": status}) == ""


def test_button_escapes_reference() -> None:
    html = webui_orders_cancel.button_html({"reference": "A<B", "status": "draft"})
    assert "A&lt;B" in html
    assert "value='A<B'" not in html


def test_cancel_confirmed_releases_fefo_reservations(conn: sqlite3.Connection) -> None:
    _confirmed_order(conn)
    # FEFO held 80 from the earliest-expiry lot and 20 from the next.
    assert _reserved(conn) == [80, 20]

    body = webui_orders_cancel.handle_cancel(
        conn, {"reference": "ORD-1", "reason": "customer changed mind"}, actor="sam"
    )

    assert _status(conn, "ORD-1") == "cancelled"
    assert _reserved(conn) == [0, 0]
    assert "cancelled" in body
    assert "100 reserved unit(s) released" in body
    # The stock itself never left, so on-hand is untouched.
    on_hand = [int(row[0]) for row in conn.execute("SELECT qty_units FROM stock ORDER BY lot_id")]
    assert on_hand == [80, 120]


def test_cancel_draft_order(conn: sqlite3.Connection) -> None:
    orders.create_order(
        conn, customer_code="ACME", reference="ORD-2", lines=[("SKU-1", 5)], actor="sam"
    )
    body = webui_orders_cancel.handle_cancel(conn, {"reference": "ORD-2"}, actor="sam")
    assert _status(conn, "ORD-2") == "cancelled"
    assert "0 reserved unit(s) released" in body


@pytest.mark.parametrize("status", ["picking", "packed", "shipped", "delivered", "cancelled"])
def test_cancel_refused_once_picking_or_later(conn: sqlite3.Connection, status: str) -> None:
    _confirmed_order(conn)
    conn.execute("UPDATE orders SET status = ? WHERE reference = 'ORD-1'", (status,))
    conn.commit()
    with pytest.raises(FrostlineError, match="cannot be cancelled from the screen"):
        webui_orders_cancel.handle_cancel(conn, {"reference": "ORD-1"}, actor="sam")
    assert _status(conn, "ORD-1") == status
    assert _reserved(conn) == [80, 20]


def test_cancel_page_shows_button_or_explanation(conn: sqlite3.Connection) -> None:
    _confirmed_order(conn)
    page = webui_orders_cancel.cancel_page(conn, {"reference": "ORD-1"})
    assert "Cancel order" in page
    assert "100 reserved unit(s)" in page

    conn.execute("UPDATE orders SET status = 'packed' WHERE reference = 'ORD-1'")
    conn.commit()
    page = webui_orders_cancel.cancel_page(conn, {"reference": "ORD-1"})
    assert "Cancel order" not in page
    assert "packed" in page
    assert "cannot be cancelled" in page


def test_cancel_unknown_order_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(FrostlineError):
        webui_orders_cancel.handle_cancel(conn, {"reference": "NOPE"}, actor="sam")
    with pytest.raises(FrostlineError):
        webui_orders_cancel.handle_cancel(conn, {"reference": "  "}, actor="sam")
