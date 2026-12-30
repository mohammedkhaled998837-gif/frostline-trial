"""Deep boundary tests for energy consumption, tariffs, and allocation.

These pin the period-boundary rules (baseline at start midnight,
closing-midnight reading counts, one second later does not), reset
placement at each boundary, tariff window edges, half-up cost
rounding, and largest-remainder ties reconciling to the cent.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from frostline import energy, energy_allocation, sites
from frostline.energy_schema import apply_energy_schema
from frostline.errors import StateError, ValidationError
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product

PERIOD = {"period_start": "2026-11-01", "period_end": "2026-11-30"}


@pytest.fixture()
def econn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_energy_schema(conn)
    seed_chamber(conn, "FZ-01")
    sites.create_site(conn, code="EAST", name="East cold store")
    yield conn


def make_meter(conn: sqlite3.Connection, code: str = "FZ1-METER") -> dict:
    return energy.create_meter(conn, code=code, name="Freezer 1 meter", chamber_code="FZ-01")


def reading(
    conn: sqlite3.Connection,
    milli: int,
    at: str,
    kind: str = "normal",
    meter: str = "FZ1-METER",
) -> dict:
    return energy.record_reading(
        conn, meter, cumulative_milli_kwh=milli, read_at=at, reading_kind=kind
    )


def consumption(conn: sqlite3.Connection) -> dict:
    return energy.meter_consumption(conn, "FZ1-METER", **PERIOD)


def seed_stored(conn: sqlite3.Connection, *, customer_code: str, qty: int, day: str) -> None:
    chamber_id = int(conn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()["id"])
    location_id = seed_location(conn, chamber_id, f"FZ-01-{customer_code}")
    customer_id = seed_customer(conn, customer_code)
    product_id = seed_product(conn, customer_id, f"{customer_code}-SKU")
    lot_id = seed_lot(conn, product_id, f"{customer_code}-LOT")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('receive', ?, NULL, ?, ?, '', 'operator', '', ?)",
        (lot_id, location_id, qty, f"{day}T08:00:00Z"),
    )
    conn.commit()


# -- parse/format boundaries ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "milli"),
    [
        ("0", 0),
        ("0.001", 1),
        ("0.01", 10),
        ("0.1", 100),
        ("1.000", 1000),
        ("1234.567", 1234567),
        (" 42.5 kWh ", 42500),
        ("42.500", 42500),
    ],
)
def test_parse_kwh_milli_boundaries(text: str, milli: int) -> None:
    assert energy.parse_kwh_milli(text) == milli


@pytest.mark.parametrize(
    "text", ["1.0001", "-0.001", "-1", "nan", "inf", "-inf", "1,000", "", "abc", "1.2.3"]
)
def test_parse_kwh_milli_rejects(text: str) -> None:
    with pytest.raises(ValidationError):
        energy.parse_kwh_milli(text)


@pytest.mark.parametrize(
    ("milli", "text"),
    [
        (0, "0"),
        (1, "0.001"),
        (10, "0.01"),
        (100, "0.1"),
        (1000, "1"),
        (1234567, "1234.567"),
        (42500, "42.5"),
        (-1500, "-1.5"),
        (-1, "-0.001"),
    ],
)
def test_format_kwh_boundaries(milli: int, text: str) -> None:
    assert energy.format_kwh(milli) == text
    if milli >= 0:
        assert energy.parse_kwh_milli(text) == milli


def test_period_length_boundaries() -> None:
    start = date(2026, 1, 1)
    ok_end = start + timedelta(days=energy.MAX_PERIOD_DAYS - 1)
    assert energy.parse_period(start.isoformat(), ok_end.isoformat()) == (start, ok_end)
    with pytest.raises(ValidationError):
        energy.parse_period(start.isoformat(), (ok_end + timedelta(days=1)).isoformat())
    assert energy.parse_period("2026-12-01", "2026-12-01") == (
        date(2026, 12, 1),
        date(2026, 12, 1),
    )


# -- consumption period boundaries ----------------------------------------------


def test_baseline_exactly_at_start_midnight(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-11-01T00:00:00Z")
    reading(econn, 130_000, "2026-12-01T00:00:00Z")  # closing midnight
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 30_000
    assert result["complete"] is True
    assert result["coverage_from"] == "2026-11-01T00:00:00Z"
    assert result["coverage_to"] == "2026-12-01T00:00:00Z"
    assert result["readings_used"] == 2


def test_reading_one_second_after_closing_midnight_excluded(
    econn: sqlite3.Connection,
) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-10-31T00:00:00Z")
    reading(econn, 110_000, "2026-11-15T00:00:00Z")
    reading(econn, 999_000, "2026-12-01T00:00:01Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 10_000
    assert result["coverage_to"] == "2026-11-15T00:00:00Z"
    assert result["complete"] is False


def test_reading_on_end_date_midnight_counts_complete(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-10-15T00:00:00Z")
    reading(econn, 120_000, "2026-11-30T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 20_000
    assert result["complete"] is True


def test_baseline_only_no_in_period_reading(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-10-15T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 0
    assert result["readings_used"] == 1
    assert result["coverage_from"] == "2026-10-15T00:00:00Z"
    assert result["coverage_to"] == "2026-10-15T00:00:00Z"
    assert result["complete"] is False


def test_single_in_period_reading_is_partial_baseline(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-11-20T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 0
    assert result["complete"] is False
    assert result["coverage_from"] == "2026-11-20T00:00:00Z"


def test_reset_at_closing_midnight_contributes_nothing(
    econn: sqlite3.Connection,
) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-11-01T00:00:00Z")
    reading(econn, 140_000, "2026-11-30T00:00:00Z")
    reading(econn, 0, "2026-12-01T00:00:00Z", kind="reset")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 40_000
    assert result["resets"] == 1
    assert result["complete"] is True


def test_reset_as_first_in_period_reading_becomes_baseline(
    econn: sqlite3.Connection,
) -> None:
    make_meter(econn)
    reading(econn, 5_000, "2026-11-10T00:00:00Z", kind="replacement")
    reading(econn, 25_000, "2026-11-30T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 20_000
    assert result["resets"] == 0  # baseline reset is not an in-period segment
    assert result["complete"] is False


def test_reset_exactly_at_start_midnight_is_baseline(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 900_000, "2026-10-20T00:00:00Z")
    reading(econn, 0, "2026-11-01T00:00:00Z", kind="reset")
    reading(econn, 30_000, "2026-12-01T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 30_000
    assert result["complete"] is True


def test_equal_dial_readings_zero_segment_allowed(econn: sqlite3.Connection) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-11-01T00:00:00Z")
    reading(econn, 100_000, "2026-11-15T00:00:00Z")
    reading(econn, 100_000, "2026-12-01T00:00:00Z")
    result = consumption(econn)
    assert result["consumption_milli_kwh"] == 0
    assert result["complete"] is True


def test_backdated_reading_equal_to_following_allowed_above_rejected(
    econn: sqlite3.Connection,
) -> None:
    make_meter(econn)
    reading(econn, 100_000, "2026-11-01T00:00:00Z")
    reading(econn, 150_000, "2026-11-20T00:00:00Z")
    reading(econn, 150_000, "2026-11-10T00:00:00Z")  # equal to following: flat dial
    with pytest.raises(ValidationError):
        reading(econn, 150_001, "2026-11-05T00:00:00Z")


def test_retire_on_installed_date_equality(econn: sqlite3.Connection) -> None:
    energy.create_meter(
        econn,
        code="M-1",
        name="Meter",
        chamber_code="FZ-01",
        installed_on="2026-06-01",
    )
    with pytest.raises(ValidationError):
        energy.retire_meter(econn, "M-1", retired_on="2026-05-31")
    retired = energy.retire_meter(econn, "M-1", retired_on="2026-06-01")
    assert retired["status"] == "retired"


# -- tariff window edges ---------------------------------------------------------


def test_tariff_effective_from_exactly_period_start(econn: sqlite3.Connection) -> None:
    energy_allocation.create_tariff(
        econn, code="T-1", name="Flat", cents_per_kwh=30, effective_from="2026-11-01"
    )
    tariff = energy_allocation.resolve_tariff(econn, period_start=date(2026, 12, 1))
    assert tariff["code"] == "T-1"


def test_tariff_ending_on_period_start_still_covers(econn: sqlite3.Connection) -> None:
    energy_allocation.create_tariff(
        econn,
        code="T-OLD",
        name="Old",
        cents_per_kwh=20,
        effective_from="2026-01-01",
        effective_to="2026-12-01",
    )
    tariff = energy_allocation.resolve_tariff(
        econn, period_start=date(2026, 12, 1), tariff_code="T-OLD"
    )
    assert tariff["code"] == "T-OLD"
    with pytest.raises(StateError):
        energy_allocation.resolve_tariff(econn, period_start=date(2026, 12, 2), tariff_code="T-OLD")


def test_tariff_ended_day_before_start_does_not_resolve(
    econn: sqlite3.Connection,
) -> None:
    energy_allocation.create_tariff(
        econn,
        code="T-OLD",
        name="Old",
        cents_per_kwh=20,
        effective_from="2026-01-01",
        effective_to="2026-11-30",
    )
    with pytest.raises(StateError):
        energy_allocation.resolve_tariff(econn, period_start=date(2026, 12, 1))


def test_tariff_same_effective_from_latest_created_wins(
    econn: sqlite3.Connection,
) -> None:
    energy_allocation.create_tariff(
        econn, code="T-A", name="A", cents_per_kwh=20, effective_from="2026-11-01"
    )
    energy_allocation.create_tariff(
        econn, code="T-B", name="B", cents_per_kwh=25, effective_from="2026-11-01"
    )
    tariff = energy_allocation.resolve_tariff(econn, period_start=date(2026, 12, 15))
    assert tariff["code"] == "T-B"


def test_tariff_single_day_window(econn: sqlite3.Connection) -> None:
    tariff = energy_allocation.create_tariff(
        econn,
        code="T-DAY",
        name="Day",
        cents_per_kwh=10,
        effective_from="2026-11-01",
        effective_to="2026-11-01",
    )
    assert tariff["effective_to"] == "2026-11-01"
    with pytest.raises(ValidationError):
        energy_allocation.create_tariff(
            econn,
            code="T-BAD",
            name="Bad",
            cents_per_kwh=10,
            effective_from="2026-12-02",
            effective_to="2026-11-01",
        )


@pytest.mark.parametrize(
    ("milli", "rate", "cents"),
    [
        (0, 100, 0),
        (4, 100, 0),  # 0.4c rounds down
        (5, 100, 1),  # exactly half a cent rounds up
        (15, 100, 2),  # 1.5c rounds up
        (499, 1, 0),
        (500, 1, 1),
        (1500, 1, 2),
        (1000, 33, 33),
    ],
)
def test_cost_cents_half_up_boundaries(milli: int, rate: int, cents: int) -> None:
    assert energy_allocation.cost_cents(milli, rate) == cents


# -- allocation ties and invariants ----------------------------------------------


def setup_allocation(conn: sqlite3.Connection, *, consumption_milli: int, rate: int = 100) -> None:
    make_meter(conn)
    energy_allocation.create_tariff(
        conn, code="T-1", name="Flat", cents_per_kwh=rate, effective_from="2026-01-01"
    )
    reading(conn, 0, "2026-11-01T00:00:00Z")
    reading(conn, consumption_milli, "2026-12-01T00:00:00Z")


def test_allocation_single_cent_tie_breaks_by_customer_code(
    econn: sqlite3.Connection,
) -> None:
    setup_allocation(econn, consumption_milli=10)  # 10 milli-kWh at 100c = 1c
    seed_stored(econn, customer_code="BETA", qty=10, day="2026-11-01")
    seed_stored(econn, customer_code="ACME", qty=10, day="2026-11-01")
    report = energy_allocation.allocate_energy_cost(econn, **PERIOD)
    assert report["total_cost_cents"] == 1
    shares = {row["customer_code"]: row["allocated_cents"] for row in report["customers"]}
    assert shares == {"ACME": 1, "BETA": 0}
    assert report["allocated_cents"] + report["unallocated_cents"] == 1


def test_allocation_zero_cost_shares_zero(econn: sqlite3.Connection) -> None:
    setup_allocation(econn, consumption_milli=0)
    seed_stored(econn, customer_code="ACME", qty=10, day="2026-11-01")
    report = energy_allocation.allocate_energy_cost(econn, **PERIOD)
    assert report["total_cost_cents"] == 0
    assert report["customers"][0]["allocated_cents"] == 0
    assert report["unallocated_cents"] == 0


def test_allocation_reconciles_seeded_weights(econn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    setup_allocation(econn, consumption_milli=rng.randint(1, 500_000), rate=37)
    for index in range(5):
        seed_stored(
            econn,
            customer_code=f"CUST-{index}",
            qty=rng.randint(1, 90),
            day=f"2026-11-{rng.randint(1, 28):02d}",
        )
    report = energy_allocation.allocate_energy_cost(econn, **PERIOD)
    assert report["allocated_cents"] + report["unallocated_cents"] == report["total_cost_cents"]
    assert sum(row["allocated_cents"] for row in report["customers"]) == report["allocated_cents"]
    assert report["unallocated_cents"] == 0  # stock present, everything allocated
    for row in report["customers"]:
        assert row["allocated_cents"] >= 0


def test_efficiency_ratio_half_up_and_previous_empty(econn: sqlite3.Connection) -> None:
    """5 milli-kWh over 2 unit-days = 2.5, reported half-up as 3."""
    make_meter(econn)
    reading(econn, 0, "2026-11-28T00:00:00Z")
    reading(econn, 5, "2026-11-30T00:00:00Z")
    seed_stored(econn, customer_code="ACME", qty=1, day="2026-11-28")
    report = energy_allocation.efficiency_report(
        econn, period_start="2026-11-28", period_end="2026-11-29"
    )
    (row,) = report["chambers"]
    assert row["unit_days"] == 2
    assert row["consumption_milli_kwh"] == 5
    assert row["milli_kwh_per_unit_day"] == 3
    # Nothing stored in the previous period: no ratio, no delta invented.
    assert row["previous_milli_kwh_per_unit_day"] is None
    assert row["delta_milli_kwh_per_unit_day"] is None
    assert row["delta_basis_points"] is None
