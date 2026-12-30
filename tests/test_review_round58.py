"""Review round 58: supplier and quarantine fences wired in.

Round 57 wired the credit/customer fences into order confirmation;
the supplier quality and location quarantine fences were still
consulted nowhere. Purchase-order creation and approval now consult
the quality fence, and stock putaway/movement consult the quarantine
fence, each inside its transaction before any write.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import inventory, purchasing, quarantine, supplierhold
from frostline.errors import StateError
from frostline.purchasing_schema import apply_purchasing_schema
from frostline.quarantine_schema import apply_quarantine_schema
from frostline.supplierhold_schema import apply_supplierhold_schema
from inventory_helpers import make_lot, seeded

__all__ = ["seeded"]


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_purchasing_schema(conn)
    purchasing.create_supplier(conn, code="FILM-CO", name="Film Co")
    return conn


def test_quality_hold_refuses_purchase_order_creation(
    pconn: sqlite3.Connection,
) -> None:
    apply_supplierhold_schema(pconn)
    supplierhold.place_hold(pconn, "FILM-CO", "Contaminated film batch", actor="qa")
    with pytest.raises(StateError, match="quality hold"):
        purchasing.create_purchase_order(
            pconn,
            supplier_code="FILM-CO",
            lines=[{"item_code": "STRETCH-FILM", "qty": 10, "unit_cents": 250}],
        )
    assert purchasing.list_purchase_orders(pconn) == []


def test_quality_hold_refuses_purchase_order_approval(
    pconn: sqlite3.Connection,
) -> None:
    order = purchasing.create_purchase_order(
        pconn,
        supplier_code="FILM-CO",
        lines=[{"item_code": "STRETCH-FILM", "qty": 10, "unit_cents": 250}],
    )
    apply_supplierhold_schema(pconn)
    supplierhold.place_hold(pconn, "FILM-CO", "Failed audit", actor="qa")
    with pytest.raises(StateError, match="quality hold"):
        purchasing.approve_purchase_order(pconn, order["number"])
    assert purchasing.get_purchase_order(pconn, order["number"])["status"] == "draft"


def test_released_quality_hold_lets_order_proceed(
    pconn: sqlite3.Connection,
) -> None:
    apply_supplierhold_schema(pconn)
    hold = supplierhold.place_hold(pconn, "FILM-CO", "Failed audit", actor="qa")
    supplierhold.release_hold(pconn, hold["id"], actor="qa")
    order = purchasing.create_purchase_order(
        pconn,
        supplier_code="FILM-CO",
        lines=[{"item_code": "STRETCH-FILM", "qty": 10, "unit_cents": 250}],
    )
    approved = purchasing.approve_purchase_order(pconn, order["number"])
    assert approved["status"] == "approved"


def test_quarantine_refuses_putaway(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    apply_quarantine_schema(seeded)
    quarantine.place_hold(seeded, "FZ-A01", "Pest droppings", zone_kind="pest", actor="qa")
    with pytest.raises(StateError, match="quarantine"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    assert inventory.get_lot(seeded, lot_id=lot["id"])["on_hand_units"] == 0


def test_quarantine_refuses_move_in_and_out(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    apply_quarantine_schema(seeded)
    destination_hold = quarantine.place_hold(seeded, "FZ-A02", "Temperature excursion", actor="qa")
    with pytest.raises(StateError, match="quarantine"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=5,
        )
    quarantine.release_hold(seeded, destination_hold["id"], actor="qa")
    quarantine.place_hold(seeded, "FZ-A01", "Pest droppings", zone_kind="pest", actor="qa")
    with pytest.raises(StateError, match="quarantine"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=5,
        )
    assert inventory.get_lot(seeded, lot_id=lot["id"])["on_hand_units"] == 20


def test_released_quarantine_lets_stock_move(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    apply_quarantine_schema(seeded)
    hold = quarantine.place_hold(seeded, "FZ-A02", "Temperature excursion", actor="qa")
    quarantine.release_hold(seeded, hold["id"], actor="qa")
    moved = inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="FZ-A01",
        to_location_code="FZ-A02",
        qty=5,
    )
    assert moved["to"]["qty_units"] == 5
