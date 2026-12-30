"""Service tests for energy meters, readings, tariffs, allocation."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date

import pytest

from frostline import energy, energy_allocation, sites
from frostline.energy_schema import apply_energy_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product


@pytest.fixture()
def econn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_energy_schema(conn)
    seed_chamber(conn, "FZ-01")
    seed_chamber(
        conn,
        "CH-01",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5000,
        target_milli=2000,
    )
    sites.create_site(conn, code="EAST", name="East cold store")
    yield conn


def make_meter(conn: sqlite3.Connection, code: str = "FZ1-METER", **kwargs: object) -> dict:
    defaults: dict[str, object] = {"name": "Freezer 1 meter", "chamber_code": "FZ-01"}
    defaults.update(kwargs)
    return energy.create_meter(conn, code=code, **defaults)  # type: ignore[arg-type]


def reading(
    conn: sqlite3.Connection,
    meter: str,
    kwh: str,
    at: str,
    kind: str = "normal",
) -> dict:
    return energy.record_reading(
        conn,
        meter,
        cumulative_milli_kwh=energy.parse_kwh_milli(kwh),
        read_at=at,
        reading_kind=kind,
    )


def seed_movement(
    conn: sqlite3.Connection,
    *,
    lot_id: int,
    kind: str,
    qty: int,
    day: str,
    from_location_id: int | None = None,
    to_location_id: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, '', 'operator', '', ?)",
        (kind, lot_id, from_location_id, to_location_id, qty, f"{day}T08:00:00Z"),
    )
    conn.commit()


def seed_stored(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    chamber_code: str,
    qty: int,
    day: str,
) -> tuple[int, int]:
    """One customer lot received into a chamber location on a day."""
    chamber_id = int(
        conn.execute("SELECT id FROM chambers WHERE code = ?", (chamber_code,)).fetchone()["id"]
    )
    location_id = seed_location(conn, chamber_id, f"{chamber_code}-{customer_code}")
    customer_id = seed_customer(conn, customer_code)
    product_id = seed_product(conn, customer_id, f"{customer_code}-SKU")
    lot_id = seed_lot(conn, product_id, f"{customer_code}-LOT")
    seed_movement(conn, lot_id=lot_id, kind="receive", qty=qty, day=day, to_location_id=location_id)
    return lot_id, location_id


# -- schema ---------------------------------------------------------------


def drop_energy_tables(conn: sqlite3.Connection) -> None:
    """Simulate a pre-migration-6 database (migration creates the tables)."""
    for table in ("energy_meter_readings", "energy_tariffs", "energy_meters"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()


def test_schema_apply_idempotent_and_guard_typed(conn: sqlite3.Connection) -> None:
    drop_energy_tables(conn)
    with pytest.raises(DatabaseError):
        energy.list_meters(conn)
    apply_energy_schema(conn)
    apply_energy_schema(conn)
    assert energy.list_meters(conn) == []


def test_schema_partial_presence_refused(conn: sqlite3.Connection) -> None:
    drop_energy_tables(conn)
    conn.execute("CREATE TABLE energy_meters (id INTEGER PRIMARY KEY)")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_energy_schema(conn)


# -- milli-kWh parsing ------------------------------------------------------


def test_parse_and_format_kwh_exact() -> None:
    assert energy.parse_kwh_milli("1234.567") == 1_234_567
    assert energy.parse_kwh_milli("42 kWh") == 42_000
    assert energy.parse_kwh_milli("0.001") == 1
    assert energy.format_kwh(1_234_567) == "1234.567"
    assert energy.format_kwh(42_000) == "42"
    assert energy.format_kwh(1_500) == "1.5"
    for bad in ("1.0001", "-5", "abc", "NaN", "Infinity", ""):
        with pytest.raises(ValidationError):
            energy.parse_kwh_milli(bad)


# -- meters -----------------------------------------------------------------


def test_meter_create_chamber_and_site_scopes(econn: sqlite3.Connection) -> None:
    chamber_meter = make_meter(econn)
    assert chamber_meter["scope"] == "chamber"
    assert chamber_meter["chamber_code"] == "FZ-01"
    assert chamber_meter["chamber_kind"] == "freezer"
    assert chamber_meter["reading_count"] == 0
    assert chamber_meter["last_cumulative_kwh"] is None
    site_meter = make_meter(
        econn, "EAST-METER", name="Whole site", chamber_code=None, site_code="east"
    )
    assert site_meter["scope"] == "site"
    assert site_meter["site_code"] == "EAST"
    assert [m["code"] for m in energy.list_meters(econn)] == ["EAST-METER", "FZ1-METER"]
    assert [m["code"] for m in energy.list_meters(econn, chamber_code="FZ-01")] == ["FZ1-METER"]
    assert [m["code"] for m in energy.list_meters(econn, site_code="EAST")] == ["EAST-METER"]


def test_meter_create_validation(econn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        make_meter(econn, "M-1", chamber_code=None)
    with pytest.raises(ValidationError, match="exactly one"):
        make_meter(econn, "M-1", site_code="EAST")
    with pytest.raises(NotFoundError):
        make_meter(econn, "M-1", chamber_code="NOPE")
    seed_chamber(econn, "OLD-01", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        make_meter(econn, "M-1", chamber_code="OLD-01")
    make_meter(econn)
    with pytest.raises(ConflictError, match="already exists"):
        make_meter(econn)
    with pytest.raises(NotFoundError):
        energy.get_meter(econn, "NOPE")


def test_meter_retire_lifecycle(econn: sqlite3.Connection) -> None:
    make_meter(econn, installed_on="2026-01-15")
    reading(econn, "FZ1-METER", "100", "2026-12-01T00:00:00Z")
    retired = energy.retire_meter(econn, "FZ1-METER", retired_on="2026-12-20")
    assert retired["status"] == "retired"
    assert retired["retired_on"] == "2026-12-20"
    with pytest.raises(StateError, match="already retired"):
        energy.retire_meter(econn, "FZ1-METER")
    with pytest.raises(StateError, match="retired"):
        reading(econn, "FZ1-METER", "101", "2026-12-21T00:00:00Z")
    assert [m["code"] for m in energy.list_meters(econn, status="retired")] == ["FZ1-METER"]


# -- readings ---------------------------------------------------------------


def test_reading_monotonic_and_idempotent_duplicate(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    first = reading(econn, "FZ1-METER", "100.500", "2026-12-01T00:00:00Z")
    assert first["cumulative_kwh"] == "100.5"
    again = reading(econn, "FZ1-METER", "100.500", "2026-12-01T00:00:00Z")
    assert again["id"] == first["id"]
    with pytest.raises(ConflictError, match="different reading"):
        reading(econn, "FZ1-METER", "100.600", "2026-12-01T00:00:00Z")
    with pytest.raises(ValidationError, match="below the previous"):
        reading(econn, "FZ1-METER", "99", "2026-12-02T00:00:00Z")
    reading(econn, "FZ1-METER", "150", "2026-12-10T00:00:00Z")
    with pytest.raises(ValidationError, match="above the next"):
        reading(econn, "FZ1-METER", "160", "2026-12-05T00:00:00Z")
    backdated = reading(econn, "FZ1-METER", "120", "2026-12-05T00:00:00Z")
    assert backdated["cumulative_milli_kwh"] == 120_000
    rows = energy.list_readings(econn, "FZ1-METER")
    assert [row["cumulative_kwh"] for row in rows] == ["150", "120", "100.5"]
    meter = energy.get_meter(econn, "FZ1-METER")
    assert meter["reading_count"] == 3
    assert meter["last_cumulative_kwh"] == "150"


def test_reading_future_and_kind_validation(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    with pytest.raises(ValidationError, match="future"):
        reading(econn, "FZ1-METER", "1", "2999-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        reading(econn, "FZ1-METER", "1", "2026-12-01T00:00:00Z", kind="estimate")
    with pytest.raises(ValidationError):
        energy.record_reading(econn, "FZ1-METER", cumulative_milli_kwh=-1)


def test_consumption_complete_period(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, "FZ1-METER", "1000", "2026-12-01T00:00:00Z")
    reading(econn, "FZ1-METER", "1040.250", "2026-12-05T00:00:00Z")
    reading(econn, "FZ1-METER", "1100", "2026-12-11T00:00:00Z")
    result = energy.meter_consumption(
        econn, "FZ1-METER", period_start="2026-12-01", period_end="2026-12-10"
    )
    assert result["consumption_milli_kwh"] == 100_000
    assert result["consumption_kwh"] == "100"
    assert result["complete"] is True
    assert result["coverage_from"] == "2026-12-01T00:00:00Z"
    assert result["coverage_to"] == "2026-12-11T00:00:00Z"
    assert result["days"] == 10


def test_consumption_reset_and_replacement_segments(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, "FZ1-METER", "500", "2026-12-01T00:00:00Z")
    reading(econn, "FZ1-METER", "560", "2026-12-05T00:00:00Z")
    # Dial reset: final old value above, new baseline below.
    reading(econn, "FZ1-METER", "0", "2026-12-05T01:00:00Z", kind="reset")
    reading(econn, "FZ1-METER", "25", "2026-12-08T00:00:00Z")
    reading(econn, "FZ1-METER", "9000", "2026-12-08T01:00:00Z", kind="replacement")
    reading(econn, "FZ1-METER", "9015", "2026-12-11T00:00:00Z")
    result = energy.meter_consumption(
        econn, "FZ1-METER", period_start="2026-12-01", period_end="2026-12-10"
    )
    # 60 (old dial) + 25 (after reset) + 15 (new meter) = 100 kWh.
    assert result["consumption_milli_kwh"] == 100_000
    assert result["resets"] == 2
    assert result["complete"] is True


def test_consumption_partial_and_empty(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    empty = energy.meter_consumption(
        econn, "FZ1-METER", period_start="2026-12-01", period_end="2026-12-10"
    )
    assert empty["consumption_milli_kwh"] == 0
    assert empty["complete"] is False
    assert empty["coverage_from"] is None
    reading(econn, "FZ1-METER", "10", "2026-12-04T00:00:00Z")
    reading(econn, "FZ1-METER", "30", "2026-12-09T00:00:00Z")
    partial = energy.meter_consumption(
        econn, "FZ1-METER", period_start="2026-12-01", period_end="2026-12-10"
    )
    assert partial["consumption_milli_kwh"] == 20_000
    assert partial["complete"] is False
    assert partial["coverage_from"] == "2026-12-04T00:00:00Z"
    assert partial["coverage_to"] == "2026-12-09T00:00:00Z"
    with pytest.raises(ValidationError, match="before period start"):
        energy.meter_consumption(
            econn, "FZ1-METER", period_start="2026-12-10", period_end="2026-12-01"
        )


# -- tariffs ----------------------------------------------------------------


def test_tariff_create_resolve_and_window(econn: sqlite3.Connection) -> None:
    energy_allocation.create_tariff(
        econn,
        code="STD-2025",
        name="Standard 2025",
        cents_per_kwh=15,
        effective_from="2025-01-01",
        effective_to="2025-12-31",
    )
    energy_allocation.create_tariff(
        econn,
        code="STD-2026",
        name="Standard 2026",
        cents_per_kwh=18,
        effective_from="2026-01-01",
    )
    energy_allocation.create_tariff(
        econn,
        code="PEAK-2026",
        name="Peak supplement",
        cents_per_kwh=25,
        effective_from="2026-06-01",
        effective_to="2026-08-31",
    )
    assert (
        energy_allocation.resolve_tariff(econn, period_start=date(2026, 12, 1))["code"]
        == "STD-2026"
    )
    assert (
        energy_allocation.resolve_tariff(econn, period_start=date(2026, 7, 1))["code"]
        == "PEAK-2026"
    )
    explicit = energy_allocation.resolve_tariff(
        econn, period_start=date(2026, 7, 1), tariff_code="STD-2026"
    )
    assert explicit["cents_per_kwh"] == 18
    with pytest.raises(StateError, match="not effective"):
        energy_allocation.resolve_tariff(
            econn, period_start=date(2026, 12, 1), tariff_code="STD-2025"
        )
    with pytest.raises(StateError, match="no energy tariff"):
        energy_allocation.resolve_tariff(econn, period_start=date(2024, 1, 1))
    with pytest.raises(ConflictError):
        energy_allocation.create_tariff(
            econn,
            code="STD-2026",
            name="Duplicate",
            cents_per_kwh=1,
            effective_from="2026-01-01",
        )
    with pytest.raises(ValidationError):
        energy_allocation.create_tariff(
            econn,
            code="BAD",
            name="Bad window",
            cents_per_kwh=1,
            effective_from="2026-02-01",
            effective_to="2026-01-01",
        )
    assert [t["code"] for t in energy_allocation.list_tariffs(econn)] == [
        "STD-2025",
        "STD-2026",
        "PEAK-2026",
    ]


def test_cost_cents_half_up() -> None:
    assert energy_allocation.cost_cents(100_000, 10) == 1000
    assert energy_allocation.cost_cents(1_500, 10) == 15
    assert energy_allocation.cost_cents(50, 10) == 1  # 0.5 cent rounds up
    assert energy_allocation.cost_cents(49, 10) == 0
    assert energy_allocation.cost_cents(0, 10) == 0


# -- allocation -------------------------------------------------------------


def allocation_scenario(conn: sqlite3.Connection) -> None:
    """ACME 100 unit-days and BETA 150 in FZ-01 over Dec 1-10."""
    make_meter(conn)
    reading(conn, "FZ1-METER", "1000", "2026-12-01T00:00:00Z")
    reading(conn, "FZ1-METER", "1100", "2026-12-11T00:00:00Z")
    seed_stored(conn, customer_code="ACME", chamber_code="FZ-01", qty=10, day="2026-11-30")
    seed_stored(conn, customer_code="BETA", chamber_code="FZ-01", qty=30, day="2026-12-06")


def test_allocation_by_unit_days_reconciles(econn: sqlite3.Connection) -> None:
    allocation_scenario(econn)
    energy_allocation.create_tariff(
        econn, code="STD", name="Standard", cents_per_kwh=10, effective_from="2026-01-01"
    )
    report = energy_allocation.allocate_energy_cost(
        econn, period_start="2026-12-01", period_end="2026-12-10"
    )
    assert report["total_consumption_kwh"] == "100"
    assert report["total_cost_cents"] == 1000
    assert report["allocated_cents"] == 1000
    assert report["unallocated_cents"] == 0
    assert report["customers"] == [
        {"customer_code": "ACME", "unit_days": 100, "allocated_cents": 400},
        {"customer_code": "BETA", "unit_days": 150, "allocated_cents": 600},
    ]
    meter = report["meters"][0]
    assert meter["complete"] is True
    assert meter["unit_days"] == 250


def test_allocation_largest_remainder_exact_cents(econn: sqlite3.Connection) -> None:
    allocation_scenario(econn)
    energy_allocation.create_tariff(
        econn, code="ODD", name="Odd rate", cents_per_kwh=7, effective_from="2026-01-01"
    )
    # 100 kWh at 7c = 700c would split cleanly; price one kWh instead by
    # allocating a one-day slice is messy, so shrink via a second meter
    # period: Dec 1 only, ACME alone stored, cost 100 kWh * 7 = 700.
    report = energy_allocation.allocate_energy_cost(
        econn, period_start="2026-12-01", period_end="2026-12-10", tariff_code="ODD"
    )
    # 700c over weights 100/150 = 280/420 exactly; remainder logic is
    # exercised below with a 1-cent tariff on a 7 kWh meter.
    assert report["allocated_cents"] == 700
    make_meter(econn, "CH1-METER", name="Chiller meter", chamber_code="CH-01")
    reading(econn, "CH1-METER", "0", "2026-12-01T00:00:00Z")
    reading(econn, "CH1-METER", "7", "2026-12-11T00:00:00Z")
    seed_stored(econn, customer_code="GAMMA", chamber_code="CH-01", qty=10, day="2026-11-30")
    seed_stored(econn, customer_code="DELTA", chamber_code="CH-01", qty=30, day="2026-12-06")
    energy_allocation.create_tariff(
        econn,
        code="PENNY",
        name="Penny rate",
        cents_per_kwh=1,
        effective_from="2026-01-01",
    )
    sliced = energy_allocation.allocate_energy_cost(
        econn,
        period_start="2026-12-01",
        period_end="2026-12-10",
        tariff_code="PENNY",
        meter_code="CH1-METER",
    )
    # 7c over weights 100/150 = 2.8/4.2 -> floors 2/4, leftover cent
    # to the larger remainder (GAMMA).
    assert sliced["total_cost_cents"] == 7
    assert sliced["customers"] == [
        {"customer_code": "DELTA", "unit_days": 150, "allocated_cents": 4},
        {"customer_code": "GAMMA", "unit_days": 100, "allocated_cents": 3},
    ]
    assert sliced["allocated_cents"] + sliced["unallocated_cents"] == 7


def test_allocation_unallocated_without_stock(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, "FZ1-METER", "0", "2026-12-01T00:00:00Z")
    reading(econn, "FZ1-METER", "50", "2026-12-11T00:00:00Z")
    energy_allocation.create_tariff(
        econn, code="STD", name="Standard", cents_per_kwh=10, effective_from="2026-01-01"
    )
    report = energy_allocation.allocate_energy_cost(
        econn, period_start="2026-12-01", period_end="2026-12-10"
    )
    assert report["total_cost_cents"] == 500
    assert report["allocated_cents"] == 0
    assert report["unallocated_cents"] == 500
    assert report["customers"] == []


def test_allocation_site_meter_across_chambers(econn: sqlite3.Connection) -> None:
    sites.assign_chamber(econn, "FZ-01", "EAST")
    sites.assign_chamber(econn, "CH-01", "EAST")
    make_meter(econn, "EAST-METER", name="Whole site", chamber_code=None, site_code="EAST")
    reading(econn, "EAST-METER", "0", "2026-12-01T00:00:00Z")
    reading(econn, "EAST-METER", "200", "2026-12-11T00:00:00Z")
    seed_stored(econn, customer_code="ACME", chamber_code="FZ-01", qty=10, day="2026-11-30")
    seed_stored(econn, customer_code="BETA", chamber_code="CH-01", qty=10, day="2026-11-30")
    energy_allocation.create_tariff(
        econn, code="STD", name="Standard", cents_per_kwh=10, effective_from="2026-01-01"
    )
    report = energy_allocation.allocate_energy_cost(
        econn, period_start="2026-12-01", period_end="2026-12-10"
    )
    assert report["meters"][0]["chambers"] == ["CH-01", "FZ-01"]
    assert report["customers"] == [
        {"customer_code": "ACME", "unit_days": 100, "allocated_cents": 1000},
        {"customer_code": "BETA", "unit_days": 100, "allocated_cents": 1000},
    ]


def test_allocation_move_shifts_unit_days(econn: sqlite3.Connection) -> None:
    lot_id, from_location = seed_stored(
        econn, customer_code="ACME", chamber_code="FZ-01", qty=10, day="2026-11-30"
    )
    chiller_id = int(econn.execute("SELECT id FROM chambers WHERE code = 'CH-01'").fetchone()["id"])
    to_location = seed_location(econn, chiller_id, "CH-01-B1")
    seed_movement(
        econn,
        lot_id=lot_id,
        kind="move",
        qty=-10,
        day="2026-12-05",
        from_location_id=from_location,
    )
    seed_movement(
        econn,
        lot_id=lot_id,
        kind="move",
        qty=10,
        day="2026-12-05",
        to_location_id=to_location,
    )
    make_meter(econn, "CH1-METER", name="Chiller meter", chamber_code="CH-01")
    reading(econn, "CH1-METER", "0", "2026-12-01T00:00:00Z")
    reading(econn, "CH1-METER", "60", "2026-12-11T00:00:00Z")
    energy_allocation.create_tariff(
        econn, code="STD", name="Standard", cents_per_kwh=10, effective_from="2026-01-01"
    )
    report = energy_allocation.allocate_energy_cost(
        econn,
        period_start="2026-12-01",
        period_end="2026-12-10",
        meter_code="CH1-METER",
    )
    # In the chiller from Dec 5 end-of-day: 6 days * 10 units.
    assert report["customers"] == [
        {"customer_code": "ACME", "unit_days": 60, "allocated_cents": 600}
    ]


# -- efficiency -------------------------------------------------------------


def test_efficiency_chamber_kind_and_previous_period(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    seed_stored(econn, customer_code="ACME", chamber_code="FZ-01", qty=10, day="2026-10-31")
    reading(econn, "FZ1-METER", "0", "2026-11-21T00:00:00Z")
    reading(econn, "FZ1-METER", "50", "2026-12-01T00:00:00Z")
    reading(econn, "FZ1-METER", "150", "2026-12-11T00:00:00Z")
    report = energy_allocation.efficiency_report(
        econn, period_start="2026-12-01", period_end="2026-12-10"
    )
    chamber = report["chambers"][0]
    assert chamber["chamber_code"] == "FZ-01"
    assert chamber["consumption_kwh"] == "100"
    assert chamber["unit_days"] == 100
    assert chamber["milli_kwh_per_unit_day"] == 1000
    assert chamber["previous_period_start"] == "2026-11-21"
    assert chamber["previous_consumption_milli_kwh"] == 50_000
    assert chamber["previous_milli_kwh_per_unit_day"] == 500
    assert chamber["delta_milli_kwh_per_unit_day"] == 500
    assert chamber["delta_basis_points"] == 10_000
    assert chamber["complete"] is True
    kind = report["kinds"][0]
    assert kind["chamber_kind"] == "freezer"
    assert kind["milli_kwh_per_unit_day"] == 1000
    assert report["sites"] == []


def test_efficiency_site_meter_and_zero_unit_days(econn: sqlite3.Connection) -> None:
    sites.assign_chamber(econn, "FZ-01", "EAST")
    make_meter(econn, "EAST-METER", name="Whole site", chamber_code=None, site_code="EAST")
    reading(econn, "EAST-METER", "0", "2026-12-01T00:00:00Z")
    reading(econn, "EAST-METER", "80", "2026-12-11T00:00:00Z")
    report = energy_allocation.efficiency_report(
        econn, period_start="2026-12-01", period_end="2026-12-10"
    )
    assert report["chambers"] == []
    site = report["sites"][0]
    assert site["site_code"] == "EAST"
    assert site["consumption_kwh"] == "80"
    assert site["unit_days"] == 0
    assert site["milli_kwh_per_unit_day"] is None
    assert site["delta_milli_kwh_per_unit_day"] is None


def test_audit_trail_recorded(econn: sqlite3.Connection) -> None:
    make_meter(econn, actor="sam")
    reading(econn, "FZ1-METER", "1", "2026-12-01T00:00:00Z")
    energy_allocation.create_tariff(
        econn,
        code="STD",
        name="Standard",
        cents_per_kwh=10,
        effective_from="2026-01-01",
        actor="sam",
    )
    actions = [
        row["action"]
        for row in econn.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'energy.%' ORDER BY id"
        )
    ]
    assert actions == ["energy.meter.create", "energy.reading.create", "energy.tariff.create"]
