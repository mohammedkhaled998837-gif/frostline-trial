"""Review round 60: chamber and location fences wired in.

Rounds 57-59 wired the credit, customer, supplier, quarantine,
door, and sensor fences; the chamber access and location access
fences were still consulted nowhere, so stock could be put away
into, moved through, and picked from a fenced chamber or location.
Putaway, stock movement, and picking now consult both fences
inside their transactions before any write.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from tests.test_orders import add_lot, seed_warehouse, stock_row

from frostline import (
    chamberhold,
    inventory,
    locationhold,
    orders,
    orders_fulfilment,
)
from frostline.chamberhold_schema import apply_chamberhold_schema
from frostline.errors import StateError
from frostline.locationhold_schema import apply_locationhold_schema
from inventory_helpers import make_lot, seeded

__all__ = ["seeded"]

AS_OF = date(2026, 12, 26)


def test_chamber_hold_refuses_putaway(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    apply_chamberhold_schema(seeded)
    chamberhold.place_hold(seeded, "FZ-01", "Ammonia leak", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    assert inventory.get_lot(seeded, lot_id=lot["id"])["on_hand_units"] == 0


def test_location_hold_refuses_putaway(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    apply_locationhold_schema(seeded)
    locationhold.place_hold(seeded, "FZ-A01", "Rack damage", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    assert inventory.get_lot(seeded, lot_id=lot["id"])["on_hand_units"] == 0


def test_chamber_and_location_holds_refuse_move(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    apply_locationhold_schema(seeded)
    destination_hold = locationhold.place_hold(seeded, "FZ-A02", "Rack inspection", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=5,
        )
    locationhold.release_hold(seeded, destination_hold["id"], actor="ops")
    apply_chamberhold_schema(seeded)
    chamberhold.place_hold(seeded, "FZ-01", "Ammonia leak", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        inventory.move_stock(
            seeded,
            lot_id=lot["id"],
            from_location_code="FZ-A01",
            to_location_code="FZ-A02",
            qty=5,
        )
    assert inventory.get_lot(seeded, lot_id=lot["id"])["on_hand_units"] == 20


def test_released_holds_let_stock_move(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=20)
    apply_chamberhold_schema(seeded)
    apply_locationhold_schema(seeded)
    chamber_hold = chamberhold.place_hold(seeded, "FZ-01", "Drill", actor="ops")
    location_hold = locationhold.place_hold(seeded, "FZ-A02", "Count", actor="ops")
    chamberhold.release_hold(seeded, chamber_hold["id"], actor="ops")
    locationhold.release_hold(seeded, location_hold["id"], actor="ops")
    moved = inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="FZ-A01",
        to_location_code="FZ-A02",
        qty=5,
    )
    assert moved["to"]["qty_units"] == 5


@pytest.fixture()
def picking(conn: sqlite3.Connection) -> tuple[sqlite3.Connection, int]:
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, lot_code="LOT-1", expiry="2027-06-01", qty=50)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 10)])
    detail = orders.confirm_order(conn, "ORD-1", as_of=AS_OF)
    return conn, detail["lines"][0]["allocations"][0]["id"]


def test_location_hold_refuses_picking(
    picking: tuple[sqlite3.Connection, int],
) -> None:
    conn, allocation_id = picking
    apply_locationhold_schema(conn)
    locationhold.place_hold(conn, "FZ-A01-1", "Rack damage", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    row = stock_row(conn, 1)
    assert (row["qty_units"], row["reserved_units"]) == (50, 10)


def test_chamber_hold_refuses_picking_and_short_pick(
    picking: tuple[sqlite3.Connection, int],
) -> None:
    conn, allocation_id = picking
    apply_chamberhold_schema(conn)
    hold = chamberhold.place_hold(conn, "FZ-01", "Ammonia leak", actor="ops")
    with pytest.raises(StateError, match="access hold"):
        orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    with pytest.raises(StateError, match="access hold"):
        orders_fulfilment.report_short_pick(
            conn,
            "ORD-1",
            allocation_id=allocation_id,
            picked_qty=8,
            reason="2 cases crushed",
        )
    row = stock_row(conn, 1)
    assert (row["qty_units"], row["reserved_units"]) == (50, 10)
    chamberhold.release_hold(conn, hold["id"], actor="ops")
    detail = orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation_id)
    assert detail["qty_picked"] == 10
