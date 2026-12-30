"""Review round 65: pallet, container, and site fences wired in.

Rounds 57-64 wired the other ten hold fences; the pallet pool,
container cargo, and site operations fences were still consulted
nowhere, so a held pallet type could ship out, a held container
could be handled around the yard, and a held site could create,
dispatch, and receive transfers. Pallet issue (``shipped_out``),
yard check-in/move/check-out for container equipment, and
transfer creation, dispatch, and arrival now consult the fences
inside their transactions before any write. Returns, write-offs,
and repairs of held pallets stay open: the fence is on issuing,
not on accounting for pallets already out or damaged.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import (
    containerhold,
    pallethold,
    pallets,
    sitehold,
    sites,
    sites_schema,
    sites_transfers,
    yard,
)
from frostline.containerhold_schema import apply_containerhold_schema
from frostline.errors import StateError
from frostline.pallethold_schema import apply_pallethold_schema
from frostline.pallets_schema import apply_pallets_schema
from frostline.sitehold_schema import apply_sitehold_schema
from frostline.sites_transfer_reads import list_transfers
from helpers import (
    NOW,
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)


def test_pallet_hold_refuses_issue_but_not_returns(conn: sqlite3.Connection) -> None:
    apply_pallets_schema(conn)
    seed_customer(conn, "ACME")
    pallets.create_pallet_type(conn, code="EUR", name="EUR exchange pallet", deposit_cents=1250)
    pallets.record_movement(conn, "EUR", kind="received_in", qty=100)
    shipped = pallets.record_movement(conn, "EUR", kind="shipped_out", qty=40, customer_code="ACME")
    assert shipped["stock_on_hand"] == 60
    apply_pallethold_schema(conn)
    hold = pallethold.place_hold(conn, "EUR", "Fork pockets split", actor="ops")
    with pytest.raises(StateError, match="must not be issued"):
        pallets.record_movement(conn, "EUR", kind="shipped_out", qty=10, customer_code="ACME")
    movements = pallets.list_movements(conn, type_code="EUR")
    assert sorted(movement["kind"] for movement in movements) == ["received_in", "shipped_out"]
    # Accounting for pallets already out stays open under the fence.
    returned = pallets.record_movement(conn, "EUR", kind="returned", qty=15, customer_code="ACME")
    assert returned["stock_on_hand"] == 75
    pallethold.release_hold(conn, hold["id"], actor="ops")
    issued = pallets.record_movement(conn, "EUR", kind="shipped_out", qty=10, customer_code="ACME")
    assert issued["stock_on_hand"] == 65


def test_container_hold_refuses_yard_handling(conn: sqlite3.Connection) -> None:
    yard.create_vehicle(conn, plate="MSKU-1", kind="container")
    yard.create_spot(conn, code="BOX-01", kind="container")
    yard.create_spot(conn, code="BOX-02", kind="container")
    apply_containerhold_schema(conn)
    hold = containerhold.place_hold(conn, "MSKU-1", "Customs seal mismatch", actor="ops")
    with pytest.raises(StateError, match="must not be stuffed"):
        yard.check_in(conn, "MSKU-1", "BOX-01")
    containerhold.release_hold(conn, hold["id"], actor="ops")
    yard.check_in(conn, "MSKU-1", "BOX-01")
    hold = containerhold.place_hold(conn, "MSKU-1", "Customs seal mismatch", actor="ops")
    with pytest.raises(StateError, match="must not be stuffed"):
        yard.move_vehicle(conn, "MSKU-1", "BOX-02")
    with pytest.raises(StateError, match="must not be stuffed"):
        yard.check_out(conn, "MSKU-1")
    stays = yard.list_stays(conn)
    assert [(stay["spot_code"], stay["status"]) for stay in stays] == [("BOX-01", "parked")]
    containerhold.release_hold(conn, hold["id"], actor="ops")
    departed = yard.check_out(conn, "MSKU-1")
    assert departed["status"] == "departed"


def _warehouse(conn: sqlite3.Connection) -> None:
    sites_schema.apply_migration_3(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    north_chamber = seed_chamber(conn, "FZ-N")
    south_chamber = seed_chamber(conn, "FZ-S")
    sites.assign_chamber(conn, "FZ-N", "NORTH")
    sites.assign_chamber(conn, "FZ-S", "SOUTH")
    seed_location(conn, north_chamber, "A-01-1", capacity_units=100)
    seed_location(conn, south_chamber, "B-01-1", capacity_units=50)
    customer = seed_customer(conn)
    product = seed_product(conn, customer)
    lot = seed_lot(conn, product, expiry_date="2027-06-01")
    source = conn.execute("SELECT id FROM locations WHERE code = 'A-01-1'").fetchone()["id"]
    seed_stock_row(conn, lot_id=lot, location_id=int(source), qty=60)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('receive', ?, NULL, ?, 60, 'RCV-1', 'operator', '', ?)",
        (lot, source, NOW),
    )
    conn.commit()
    apply_sitehold_schema(conn)


def _transfer(conn: sqlite3.Connection) -> dict:
    return sites_transfers.create_transfer(
        conn,
        from_site_code="NORTH",
        to_site_code="SOUTH",
        lines=[
            {
                "customer_code": "ACME",
                "sku": "SKU-1",
                "lot_code": "LOT-1",
                "from_location_code": "A-01-1",
                "to_location_code": "B-01-1",
                "qty": 40,
            }
        ],
    )


def test_site_hold_refuses_transfer_creation(conn: sqlite3.Connection) -> None:
    _warehouse(conn)
    hold = sitehold.place_hold(conn, "SOUTH", "Roof leak over chamber row", actor="ops")
    with pytest.raises(StateError, match="must not receive"):
        _transfer(conn)
    assert list_transfers(conn) == []
    sitehold.release_hold(conn, hold["id"], actor="ops")
    assert _transfer(conn)["status"] == "draft"


def test_site_hold_refuses_dispatch_and_arrival(conn: sqlite3.Connection) -> None:
    _warehouse(conn)
    transfer = _transfer(conn)
    hold = sitehold.place_hold(conn, "NORTH", "Ammonia alarm under investigation", actor="ops")
    with pytest.raises(StateError, match="must not receive"):
        sites_transfers.dispatch_transfer(conn, transfer["reference"])
    assert sites_transfers.get_transfer(conn, transfer["reference"])["status"] == "draft"
    sitehold.release_hold(conn, hold["id"], actor="ops")
    dispatched = sites_transfers.dispatch_transfer(conn, transfer["reference"])
    assert dispatched["status"] == "dispatched"
    line_id = dispatched["lines"][0]["id"]
    hold = sitehold.place_hold(conn, "SOUTH", "Roof leak over chamber row", actor="ops")
    with pytest.raises(StateError, match="must not receive"):
        sites_transfers.arrive_transfer(
            conn, transfer["reference"], [{"line_id": line_id, "qty_received": 40}]
        )
    assert sites_transfers.get_transfer(conn, transfer["reference"])["status"] == "dispatched"
    sitehold.release_hold(conn, hold["id"], actor="ops")
    arrived = sites_transfers.arrive_transfer(
        conn, transfer["reference"], [{"line_id": line_id, "qty_received": 40}]
    )
    assert arrived["status"] == "received"
