"""Multi-site services: sites, chamber assignment, transfers, reports."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import sites, sites_schema, sites_transfers
from frostline.errors import (
    CapacityError,
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.inventory_queries import verify_inventory
from helpers import (
    NOW,
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Two sites, a freezer at each, stock at the north site."""
    sites_schema.apply_migration_3(conn)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Europe/Berlin")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Africa/Cairo")
    north_chamber = seed_chamber(conn, "FZ-N")
    south_chamber = seed_chamber(conn, "FZ-S")
    sites.assign_chamber(conn, "FZ-N", "NORTH")
    sites.assign_chamber(conn, "FZ-S", "SOUTH")
    seed_location(conn, north_chamber, "A-01-1", capacity_units=100)
    seed_location(conn, south_chamber, "B-01-1", capacity_units=50)
    seed_location(conn, south_chamber, "Q-01", kind="quarantine")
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
    return conn


def make_transfer(conn: sqlite3.Connection, qty: int = 40, **overrides: object) -> dict:
    line = {
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-1",
        "from_location_code": "A-01-1",
        "to_location_code": "B-01-1",
        "qty": qty,
    }
    line.update(overrides)
    return sites_transfers.create_transfer(
        conn, from_site_code="NORTH", to_site_code="SOUTH", lines=[line]
    )


def stock_at(conn: sqlite3.Connection, location_code: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS qty FROM stock s "
        "JOIN locations l ON l.id = s.location_id WHERE l.code = ?",
        (location_code,),
    ).fetchone()
    return int(row["qty"])


# --- schema ---------------------------------------------------------------


def test_apply_migration_3_is_idempotent(conn: sqlite3.Connection) -> None:
    sites_schema.apply_migration_3(conn)
    sites_schema.apply_migration_3(conn)
    assert sites_schema.sites_schema_present(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(chambers)")}
    assert "site_id" in columns


def test_migration_sql_creates_tables(conn: sqlite3.Connection) -> None:
    # Schema v4 already includes the sites tables; drop them to simulate
    # a pre-sites database, then prove the migration SQL recreates them.
    conn.executescript(
        "DROP TABLE IF EXISTS site_transfer_lines;"
        "DROP TABLE IF EXISTS site_transfers;"
        "DROP TABLE IF EXISTS sites;"
        "DROP INDEX IF EXISTS idx_chambers_site;"
        "ALTER TABLE chambers DROP COLUMN site_id;"
    )
    assert not sites_schema.sites_schema_present(conn)
    conn.executescript(sites_schema.MIGRATION_3_SQL)
    assert sites_schema.sites_schema_present(conn)


# --- sites CRUD -----------------------------------------------------------


def test_site_crud_and_validation(warehouse: sqlite3.Connection) -> None:
    created = sites.create_site(
        warehouse, code="east", name="East depot", city="Port Said", country="Egypt"
    )
    assert created["code"] == "EAST"
    assert created["chamber_count"] == 0
    with pytest.raises(ConflictError):
        sites.create_site(warehouse, code="EAST", name="Duplicate")
    with pytest.raises(ValidationError):
        sites.create_site(warehouse, code="WEST", name="West", timezone="Mars/Olympus")
    with pytest.raises(NotFoundError):
        sites.get_site(warehouse, "NOPE")
    updated = sites.update_site(warehouse, "EAST", timezone="UTC", city="Ismailia")
    assert updated["city"] == "Ismailia"
    assert [s["code"] for s in sites.list_sites(warehouse, search="cold")] == ["NORTH", "SOUTH"]
    assert sites.get_site(warehouse, "north")["active_chamber_count"] == 1


def test_site_status_lifecycle(warehouse: sqlite3.Connection) -> None:
    sites.create_site(warehouse, code="EAST", name="East depot")
    assert sites.set_site_status(warehouse, "EAST", "inactive")["status"] == "inactive"
    assert sites.set_site_status(warehouse, "EAST", "active")["status"] == "active"
    with pytest.raises(StateError):
        sites.set_site_status(warehouse, "EAST", "active")
    # NORTH has an active chamber: closing is refused.
    with pytest.raises(StateError, match="active chamber"):
        sites.set_site_status(warehouse, "NORTH", "closed")
    sites.assign_chamber(warehouse, "FZ-N", None)
    assert sites.set_site_status(warehouse, "NORTH", "closed")["status"] == "closed"
    with pytest.raises(StateError, match="cannot reopen"):
        sites.set_site_status(warehouse, "NORTH", "active")
    with pytest.raises(StateError, match="closed"):
        sites.assign_chamber(warehouse, "FZ-N", "NORTH")


def test_assign_and_unassign_chamber(warehouse: sqlite3.Connection) -> None:
    moved = sites.assign_chamber(warehouse, "FZ-N", "SOUTH")
    assert moved["site_code"] == "SOUTH"
    cleared = sites.assign_chamber(warehouse, "FZ-N", None)
    assert cleared["site_code"] == ""
    with pytest.raises(NotFoundError):
        sites.assign_chamber(warehouse, "FZ-X", "SOUTH")


# --- transfer lifecycle ---------------------------------------------------


def test_full_transfer_lifecycle(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse)
    assert transfer["status"] == "draft"
    assert transfer["reference"].startswith("TRF-")
    assert stock_at(warehouse, "A-01-1") == 60  # draft moves nothing

    dispatched = sites_transfers.dispatch_transfer(warehouse, transfer["reference"])
    assert dispatched["status"] == "dispatched"
    assert dispatched["total_in_transit_units"] == 40
    assert stock_at(warehouse, "A-01-1") == 20
    assert verify_inventory(warehouse)["ok"]

    line_id = dispatched["lines"][0]["id"]
    arrived = sites_transfers.arrive_transfer(
        warehouse, transfer["reference"], [{"line_id": line_id, "qty_received": 40}]
    )
    assert arrived["status"] == "received"
    assert arrived["closed_at"]
    assert stock_at(warehouse, "B-01-1") == 40
    assert verify_inventory(warehouse)["ok"]


def test_partial_arrival_damage_and_short_close(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse)
    dispatched = sites_transfers.dispatch_transfer(warehouse, transfer["reference"])
    line_id = dispatched["lines"][0]["id"]

    partial = sites_transfers.arrive_transfer(
        warehouse,
        transfer["reference"],
        [
            {
                "line_id": line_id,
                "qty_received": 30,
                "qty_damaged": 5,
                "quarantine_location_code": "Q-01",
            }
        ],
        damage_reason="crushed corner",
    )
    assert partial["status"] == "partially_received"
    assert partial["total_in_transit_units"] == 5
    assert stock_at(warehouse, "B-01-1") == 30
    assert stock_at(warehouse, "Q-01") == 5
    event = warehouse.execute("SELECT * FROM damage_events").fetchone()
    assert event["disposition"] == "quarantine"
    assert event["reason"] == "crushed corner"
    assert verify_inventory(warehouse)["ok"]

    closed = sites_transfers.arrive_transfer(warehouse, transfer["reference"], [], close=True)
    assert closed["status"] == "received"
    assert closed["total_short_units"] == 5
    assert verify_inventory(warehouse)["ok"]


def test_damaged_without_quarantine_is_disposed(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse, qty=10)
    dispatched = sites_transfers.dispatch_transfer(warehouse, transfer["reference"])
    line_id = dispatched["lines"][0]["id"]
    arrived = sites_transfers.arrive_transfer(
        warehouse,
        transfer["reference"],
        [{"line_id": line_id, "qty_received": 8, "qty_damaged": 2}],
    )
    assert arrived["status"] == "received"
    assert stock_at(warehouse, "B-01-1") == 8
    event = warehouse.execute("SELECT * FROM damage_events").fetchone()
    assert event["disposition"] == "dispose"
    assert verify_inventory(warehouse)["ok"]


def test_cancel_only_from_draft(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse, qty=10)
    cancelled = sites_transfers.cancel_transfer(warehouse, transfer["reference"])
    assert cancelled["status"] == "cancelled"
    assert stock_at(warehouse, "A-01-1") == 60

    second = make_transfer(warehouse, qty=10)
    sites_transfers.dispatch_transfer(warehouse, second["reference"])
    with pytest.raises(StateError, match="only a draft"):
        sites_transfers.cancel_transfer(warehouse, second["reference"])
    with pytest.raises(StateError, match="only a draft"):
        sites_transfers.dispatch_transfer(warehouse, second["reference"])


def test_duplicate_lines_merge_and_reference_sequence(warehouse: sqlite3.Connection) -> None:
    line = {
        "customer_code": "ACME",
        "sku": "SKU-1",
        "lot_code": "LOT-1",
        "from_location_code": "A-01-1",
        "to_location_code": "B-01-1",
        "qty": 5,
    }
    transfer = sites_transfers.create_transfer(
        warehouse, from_site_code="NORTH", to_site_code="SOUTH", lines=[line, dict(line)]
    )
    assert len(transfer["lines"]) == 1
    assert transfer["total_planned_units"] == 10
    second = make_transfer(warehouse, qty=5)
    assert second["reference"] != transfer["reference"]
    with pytest.raises(ConflictError):
        sites_transfers.create_transfer(
            warehouse,
            from_site_code="NORTH",
            to_site_code="SOUTH",
            lines=[line],
            reference=transfer["reference"],
        )


# --- transfer guards ------------------------------------------------------


def test_create_guards(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="must differ"):
        sites_transfers.create_transfer(
            warehouse, from_site_code="NORTH", to_site_code="NORTH", lines=[{}]
        )
    with pytest.raises(StateError, match="not at site"):
        make_transfer(warehouse, from_location_code="B-01-1")
    with pytest.raises(InsufficientStockError):
        make_transfer(warehouse, qty=61)
    with pytest.raises(CapacityError):
        make_transfer(warehouse, qty=51)  # destination capacity is 50
    sites.set_site_status(warehouse, "SOUTH", "inactive")
    with pytest.raises(StateError, match="inactive"):
        make_transfer(warehouse, qty=10)


def test_temperature_compatibility_guard(warehouse: sqlite3.Connection) -> None:
    chiller = seed_chamber(
        warehouse,
        "CH-S",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5000,
        target_milli=2000,
    )
    sites.assign_chamber(warehouse, "CH-S", "SOUTH")
    seed_location(warehouse, chiller, "C-01-1")
    with pytest.raises(StateError, match="cannot be stored"):
        make_transfer(warehouse, qty=10, to_location_code="C-01-1")


def test_reserved_and_quarantine_stock_do_not_move(warehouse: sqlite3.Connection) -> None:
    warehouse.execute("UPDATE stock SET reserved_units = 55")
    warehouse.commit()
    with pytest.raises(InsufficientStockError):
        make_transfer(warehouse, qty=10)
    warehouse.execute("UPDATE stock SET reserved_units = 0")
    warehouse.execute("UPDATE lots SET status = 'quarantine'")
    warehouse.commit()
    with pytest.raises(StateError, match="only available"):
        make_transfer(warehouse, qty=10)


def test_dispatch_rechecks_stock(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse, qty=40)
    warehouse.execute("UPDATE stock SET qty_units = 30")
    warehouse.commit()
    with pytest.raises(InsufficientStockError):
        sites_transfers.dispatch_transfer(warehouse, transfer["reference"])
    assert sites.get_transfer(warehouse, transfer["reference"])["status"] == "draft"


def test_arrival_guards(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse, qty=10)
    line_id = transfer["lines"][0]["id"]
    with pytest.raises(StateError, match="only dispatched"):
        sites_transfers.arrive_transfer(
            warehouse, transfer["reference"], [{"line_id": line_id, "qty_received": 10}]
        )
    sites_transfers.dispatch_transfer(warehouse, transfer["reference"])
    with pytest.raises(ValidationError, match="in transit"):
        sites_transfers.arrive_transfer(
            warehouse, transfer["reference"], [{"line_id": line_id, "qty_received": 11}]
        )
    with pytest.raises(ValidationError, match="zero units"):
        sites_transfers.arrive_transfer(
            warehouse, transfer["reference"], [{"line_id": line_id, "qty_received": 0}]
        )
    with pytest.raises(NotFoundError):
        sites_transfers.arrive_transfer(
            warehouse, transfer["reference"], [{"line_id": 999, "qty_received": 1}]
        )


# --- reports --------------------------------------------------------------


def test_site_reports(warehouse: sqlite3.Connection) -> None:
    transfer = make_transfer(warehouse, qty=40)
    sites_transfers.dispatch_transfer(warehouse, transfer["reference"])

    occupancy = {row["site_code"]: row for row in sites.site_occupancy(warehouse)}
    assert occupancy["NORTH"]["occupied_units"] == 20
    assert occupancy["NORTH"]["capacity_units"] == 100
    assert occupancy["NORTH"]["occupancy_percent"] == 20.0
    assert occupancy["SOUTH"]["occupied_units"] == 0

    summary = sites.site_summary(warehouse, "SOUTH")
    assert summary["open_inbound_transfers"] == 1
    assert summary["in_transit_inbound_units"] == 40
    assert summary["open_excursions"] == 0

    transit = sites.in_transit_report(warehouse, "NORTH")
    assert len(transit) == 1
    assert transit[0]["in_transit_units"] == 40
    assert transit[0]["lot_code"] == "LOT-1"

    sites_transfers.arrive_transfer(
        warehouse,
        transfer["reference"],
        [{"line_id": transfer["lines"][0]["id"], "qty_received": 40}],
    )
    stock = sites.site_stock(warehouse, "SOUTH")
    assert len(stock) == 1
    assert stock[0]["qty_units"] == 40
    assert stock[0]["location_code"] == "B-01-1"
    assert sites.in_transit_report(warehouse) == []
    listed = sites.list_transfers(warehouse, status="received", to_site_code="SOUTH")
    assert [row["reference"] for row in listed] == [transfer["reference"]]


def test_unassigned_chambers_reported(warehouse: sqlite3.Connection) -> None:
    seed_chamber(warehouse, "FZ-X")
    rows = sites.site_occupancy(warehouse)
    assert rows[-1]["site_code"] == "(unassigned)"
    assert rows[-1]["chambers"] == 1
