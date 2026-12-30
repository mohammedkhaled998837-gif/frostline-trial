"""Review round 64: asset and vehicle fences wired in.

Rounds 57-60 wired the credit, customer, supplier, quarantine,
door, sensor, chamber, and location fences; the asset service
and vehicle roadworthiness fences were still consulted nowhere,
so a held asset could be transferred and worked on, and a held
vehicle could be routed, dispatched, and moved around the yard.
Asset transfer, maintenance work-order start (through the
equipment link), route creation and departure, and yard
check-in, move, and check-out now consult the fences inside
their transactions before any write.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from frostline import (
    assethold,
    assets,
    maintenance,
    maintenance_work,
    sites,
    transport,
    vehiclehold,
    yard,
)
from frostline.assethold_schema import apply_assethold_schema
from frostline.errors import StateError
from frostline.timeutil import today_utc
from frostline.vehiclehold_schema import apply_vehiclehold_schema
from helpers import seed_customer, seed_order, seed_product

ROUTE_DAY = (today_utc() - timedelta(days=1)).isoformat()


def _asset(conn: sqlite3.Connection) -> None:
    assets.register_asset(
        conn,
        code="FORK-1",
        name="Reach forklift",
        category="handling",
        acquired_on="2024-01-15",
        cost_cents=900000,
        salvage_cents=90000,
        useful_life_months=60,
        equipment_code="FORK-EQ",
    )


def test_asset_hold_refuses_transfer(conn: sqlite3.Connection) -> None:
    _asset(conn)
    sites.create_site(conn, code="SOUTH", name="South depot")
    apply_assethold_schema(conn)
    hold = assethold.place_hold(conn, "FORK-1", "Mast chain cracked", actor="ops")
    with pytest.raises(StateError, match="service hold"):
        assets.transfer_asset(conn, "FORK-1", site_code="SOUTH")
    assert assets.get_asset(conn, "FORK-1")["site_code"] is None
    assethold.release_hold(conn, hold["id"], actor="ops")
    moved = assets.transfer_asset(conn, "FORK-1", site_code="SOUTH")
    assert moved["site_code"] == "SOUTH"


def test_asset_hold_refuses_maintenance_start(conn: sqlite3.Connection) -> None:
    _asset(conn)
    maintenance.create_equipment(conn, code="FORK-EQ", name="Reach forklift", kind="forklift")
    order = maintenance_work.create_work_order(
        conn, title="Replace mast chain", equipment_code="FORK-EQ"
    )
    apply_assethold_schema(conn)
    hold = assethold.place_hold(conn, "FORK-1", "Mast chain cracked", actor="ops")
    with pytest.raises(StateError, match="service hold"):
        maintenance_work.start_work_order(conn, order["number"])
    assert maintenance_work.get_work_order(conn, order["number"])["status"] == "open"
    assethold.release_hold(conn, hold["id"], actor="ops")
    started = maintenance_work.start_work_order(conn, order["number"])
    assert started["status"] == "in_progress"


def _vehicle(conn: sqlite3.Connection) -> None:
    yard.create_vehicle(conn, plate="TRL-204")
    apply_vehiclehold_schema(conn)


def test_vehicle_hold_refuses_route_creation(conn: sqlite3.Connection) -> None:
    _vehicle(conn)
    hold = vehiclehold.place_hold(conn, "TRL-204", "Brake line leaking", actor="ops")
    with pytest.raises(StateError, match="roadworthiness hold"):
        transport.create_route(
            conn,
            route_date=ROUTE_DAY,
            vehicle_plate="TRL-204",
            driver_name="Sam Reyes",
        )
    assert transport.list_routes(conn) == []
    vehiclehold.release_hold(conn, hold["id"], actor="ops")
    route = transport.create_route(
        conn,
        route_date=ROUTE_DAY,
        vehicle_plate="TRL-204",
        driver_name="Sam Reyes",
    )
    assert route["status"] == "planned"


def test_vehicle_hold_refuses_route_departure(conn: sqlite3.Connection) -> None:
    _vehicle(conn)
    customer = seed_customer(conn, "ACME")
    product = seed_product(conn, customer, "PEAS")
    order_id = seed_order(conn, customer, "ORD-1")
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, ?)",
        (order_id, product, 10),
    )
    conn.commit()
    route = transport.create_route(
        conn,
        route_date=ROUTE_DAY,
        vehicle_plate="TRL-204",
        driver_name="Sam Reyes",
    )
    transport.add_stop(conn, route_number=route["number"], order_reference="ORD-1")
    hold = vehiclehold.place_hold(conn, "TRL-204", "Brake line leaking", actor="ops")
    with pytest.raises(StateError, match="roadworthiness hold"):
        transport.depart_route(conn, route_number=route["number"])
    assert transport.get_route(conn, route["number"])["status"] == "planned"
    vehiclehold.release_hold(conn, hold["id"], actor="ops")
    departed = transport.depart_route(conn, route_number=route["number"])
    assert departed["status"] == "in_progress"


def test_vehicle_hold_refuses_yard_moves(conn: sqlite3.Connection) -> None:
    _vehicle(conn)
    yard.create_spot(conn, code="YARD-01", kind="trailer")
    yard.create_spot(conn, code="YARD-02", kind="trailer")
    hold = vehiclehold.place_hold(conn, "TRL-204", "Brake line leaking", actor="ops")
    with pytest.raises(StateError, match="roadworthiness hold"):
        yard.check_in(conn, "TRL-204", "YARD-01")
    vehiclehold.release_hold(conn, hold["id"], actor="ops")
    yard.check_in(conn, "TRL-204", "YARD-01")
    hold = vehiclehold.place_hold(conn, "TRL-204", "Brake line leaking", actor="ops")
    with pytest.raises(StateError, match="roadworthiness hold"):
        yard.move_vehicle(conn, "TRL-204", "YARD-02")
    with pytest.raises(StateError, match="roadworthiness hold"):
        yard.check_out(conn, "TRL-204")
    stays = yard.list_stays(conn)
    assert [(stay["spot_code"], stay["status"]) for stay in stays] == [("YARD-01", "parked")]
    vehiclehold.release_hold(conn, hold["id"], actor="ops")
    departed = yard.check_out(conn, "TRL-204")
    assert departed["status"] == "departed"
