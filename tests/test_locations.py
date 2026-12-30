import sqlite3

import pytest

from frostline import locations
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from helpers import seed_chamber, seed_customer, seed_lot, seed_product, seed_stock_row


def seed_stock(conn: sqlite3.Connection, location_id: int, qty: int, reserved: int = 0) -> None:
    """Put stock in a location via raw rows, as other modules would."""
    customer_id = seed_customer(conn, name="Acme")
    product_id = seed_product(conn, customer_id, name="Peas")
    lot_id = seed_lot(conn, product_id, expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=qty, reserved=reserved)


def test_create_and_get_location(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    created = locations.create_location(
        conn,
        chamber_code="fz-01",
        code="a-01-2",
        capacity_units=40,
        aisle="a",
        rack="01",
        level="2",
        actor="sam",
    )
    assert created["code"] == "A-01-2"
    assert created["chamber_code"] == "FZ-01"
    assert created["aisle"] == "A"
    assert created["status"] == "active"
    assert created["units_stored"] == 0
    assert created["free_capacity"] == 40
    assert created["utilization_percent"] == 0.0
    assert locations.get_location(conn, "A-01-2")["id"] == created["id"]
    audit = conn.execute("SELECT * FROM audit_log WHERE entity = 'location'").fetchall()
    assert len(audit) == 1
    assert audit[0]["action"] == "location.create"
    assert audit[0]["actor"] == "sam"


def test_create_location_rejects_duplicate_code(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    seed_chamber(conn, "FZ-02")
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-1")
    with pytest.raises(ConflictError, match="already exists"):
        locations.create_location(conn, chamber_code="FZ-02", code="a-01-1")


def test_create_location_unknown_chamber(conn: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError, match="chamber"):
        locations.create_location(conn, chamber_code="NOPE", code="A-01-1")


def test_create_location_in_decommissioned_chamber(conn: sqlite3.Connection) -> None:
    seed_chamber(conn, status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        locations.create_location(conn, chamber_code="FZ-01", code="A-01-1")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"code": "has space"},
        {"code": "A-01-1", "kind": "shelfie"},
        {"code": "A-01-1", "capacity_units": -1},
    ],
)
def test_create_location_validation(conn: sqlite3.Connection, kwargs: dict) -> None:
    seed_chamber(conn)
    with pytest.raises(ValidationError):
        locations.create_location(conn, chamber_code="FZ-01", **kwargs)


def test_uncapacitated_location_reports_no_free_capacity(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    bulk = locations.create_location(
        conn, chamber_code="FZ-01", code="BULK-1", kind="bulk", capacity_units=0
    )
    assert bulk["free_capacity"] is None
    assert bulk["utilization_percent"] is None


def test_list_locations_filters_and_walk_order(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    seed_chamber(conn, "CH-01")
    locations.create_location(conn, chamber_code="FZ-01", code="B-01-1", aisle="B", rack="01")
    locations.create_location(conn, chamber_code="FZ-01", code="A-02-1", aisle="A", rack="02")
    locations.create_location(
        conn, chamber_code="FZ-01", code="A-01-1", aisle="A", rack="01", kind="shelf"
    )
    locations.create_location(conn, chamber_code="CH-01", code="C-01-1", aisle="C", rack="01")
    codes = [row["code"] for row in locations.list_locations(conn, chamber_code="FZ-01")]
    assert codes == ["A-01-1", "A-02-1", "B-01-1"]
    shelves = locations.list_locations(conn, kind="shelf")
    assert [row["code"] for row in shelves] == ["A-01-1"]
    assert locations.list_locations(conn, status="blocked") == []


def test_update_location_capacity_and_status(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-1", capacity_units=10)
    updated = locations.update_location(conn, "a-01-1", capacity_units=25, aisle="a")
    assert updated["capacity_units"] == 25
    blocked = locations.update_location(conn, "A-01-1", status="blocked")
    assert blocked["status"] == "blocked"
    # Re-applying the same status is a harmless no-op, not an error.
    assert locations.update_location(conn, "A-01-1", status="blocked")["status"] == "blocked"
    actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["location.create", "location.update", "location.update"]


def test_update_location_guards_against_stock(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    created = locations.create_location(
        conn, chamber_code="FZ-01", code="A-01-1", capacity_units=10
    )
    seed_stock(conn, int(created["id"]), qty=8, reserved=3)
    with pytest.raises(StateError, match="move the stock out"):
        locations.update_location(conn, "A-01-1", status="blocked")
    with pytest.raises(StateError, match="move the stock out"):
        locations.update_location(conn, "A-01-1", status="decommissioned")
    with pytest.raises(StateError, match="capacity cannot shrink"):
        locations.update_location(conn, "A-01-1", capacity_units=5)
    # Shrinking to exactly the stored quantity, or lifting the limit, is fine.
    assert locations.update_location(conn, "A-01-1", capacity_units=8)["free_capacity"] == 0
    assert locations.update_location(conn, "A-01-1", capacity_units=0)["free_capacity"] is None


def test_occupancy_figures(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    created = locations.create_location(
        conn, chamber_code="FZ-01", code="A-01-1", capacity_units=40
    )
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2", capacity_units=40)
    seed_stock(conn, int(created["id"]), qty=30, reserved=12)
    row = locations.occupancy(conn, code="A-01-1")[0]
    assert row["units_stored"] == 30
    assert row["units_reserved"] == 12
    assert row["units_available"] == 18
    assert row["free_capacity"] == 10
    assert row["utilization_percent"] == 75.0
    assert row["lot_count"] == 1
    chamber_rows = locations.occupancy(conn, chamber_code="FZ-01")
    assert [r["code"] for r in chamber_rows] == ["A-01-1", "A-01-2"]


def test_bulk_create_rack_range(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    created = locations.bulk_create_locations(
        conn,
        chamber_code="FZ-01",
        aisle="a",
        rack_from=1,
        rack_to=2,
        level_from=1,
        level_to=3,
        capacity_units=20,
    )
    assert [row["code"] for row in created] == [
        "A-01-1",
        "A-01-2",
        "A-01-3",
        "A-02-1",
        "A-02-2",
        "A-02-3",
    ]
    assert all(row["capacity_units"] == 20 for row in created)
    assert created[0]["rack"] == "01"
    assert created[0]["level"] == "1"
    audit = conn.execute("SELECT * FROM audit_log WHERE action = 'location.bulk_create'").fetchall()
    assert len(audit) == 1
    assert '"count":6' in audit[0]["detail"]


def test_bulk_create_with_positions_and_custom_pattern(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    created = locations.bulk_create_locations(
        conn,
        chamber_code="FZ-01",
        aisle="B",
        rack_from=1,
        rack_to=1,
        level_from=1,
        level_to=1,
        position_from=1,
        position_to=3,
        code_pattern="{aisle}{rack:02d}L{level}P{position}",
    )
    assert [row["code"] for row in created] == ["B01L1P1", "B01L1P2", "B01L1P3"]


def test_bulk_create_is_all_or_nothing_on_clash(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    with pytest.raises(ConflictError, match="nothing was created"):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="A",
            rack_from=1,
            rack_to=2,
            level_from=1,
            level_to=2,
        )
    codes = [row["code"] for row in locations.list_locations(conn)]
    assert codes == ["A-01-2"]


def test_bulk_create_rejects_ambiguous_pattern(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    # Pattern omits level while levels vary: codes would repeat.
    with pytest.raises(ValidationError, match="more than once"):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="A",
            rack_from=1,
            rack_to=1,
            level_from=1,
            level_to=3,
            code_pattern="{aisle}-{rack:02d}",
        )
    with pytest.raises(ValidationError, match="code pattern"):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="A",
            rack_from=1,
            rack_to=1,
            level_from=1,
            level_to=1,
            code_pattern="{aisle}-{bay}",
        )


def test_bulk_create_rejects_bad_ranges(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    with pytest.raises(ValidationError, match="ends before it starts"):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="A",
            rack_from=4,
            rack_to=1,
            level_from=1,
            level_to=1,
        )
    with pytest.raises(ValidationError, match="limit is"):
        locations.bulk_create_locations(
            conn,
            chamber_code="FZ-01",
            aisle="A",
            rack_from=1,
            rack_to=100,
            level_from=1,
            level_to=100,
        )


def test_find_available_respects_capacity_status_and_kind(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    full = locations.create_location(
        conn, chamber_code="FZ-01", code="A-01-1", aisle="A", rack="01", capacity_units=10
    )
    locations.create_location(
        conn, chamber_code="FZ-01", code="A-02-1", aisle="A", rack="02", capacity_units=50
    )
    locations.create_location(
        conn,
        chamber_code="FZ-01",
        code="A-03-1",
        aisle="A",
        rack="03",
        kind="bulk",
        capacity_units=0,
    )
    blocked = locations.create_location(
        conn, chamber_code="FZ-01", code="A-04-1", aisle="A", rack="04", capacity_units=50
    )
    locations.update_location(conn, str(blocked["code"]), status="blocked")
    seed_stock(conn, int(full["id"]), qty=8)

    found = locations.find_available(conn, chamber_code="FZ-01", units=5)
    assert [row["code"] for row in found] == ["A-02-1", "A-03-1"]
    # Two units still fit beside the eight already stored in A-01-1.
    found_two = locations.find_available(conn, chamber_code="FZ-01", units=2)
    assert [row["code"] for row in found_two] == ["A-01-1", "A-02-1", "A-03-1"]
    bulk_only = locations.find_available(conn, chamber_code="FZ-01", units=5, kind="bulk")
    assert [row["code"] for row in bulk_only] == ["A-03-1"]
    with pytest.raises(ValidationError):
        locations.find_available(conn, chamber_code="FZ-01", units=0)
    with pytest.raises(NotFoundError):
        locations.find_available(conn, chamber_code="NOPE", units=1)
