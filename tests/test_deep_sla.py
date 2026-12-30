"""Deep boundary tests for SLA evaluation.

These pin exact-threshold behavior: OTIF at the target passes and one
order below breaches with severity stepping at 5/10 point gaps, and
lead time and excursion tolerance are inclusive at equality.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from frostline import sla, sla_reports
from frostline.errors import ValidationError
from frostline.sla_schema import apply_sla_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_excursion,
    seed_location,
    seed_lot,
    seed_product,
    seed_sensor,
    seed_stock_row,
)

# -- SLA boundaries -------------------------------------------------------------


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sla_schema(conn)
    yield conn


def make_order(
    conn: sqlite3.Connection,
    customer_id: int,
    product_id: int,
    reference: str,
    *,
    status: str = "shipped",
    created_at: str = "2026-12-10T08:00:00Z",
    requested_ship_at: str = "2026-12-11T08:00:00Z",
    shipped_at: str = "2026-12-11T07:00:00Z",
    ordered: int = 10,
    shipped: int = 10,
) -> None:
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
        "shipped_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, requested_ship_at, shipped_at, created_at),
    )
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, ?, ?, ?)",
        (cursor.lastrowid, product_id, ordered, shipped, shipped),
    )
    conn.commit()


def seed_customer_product(conn: sqlite3.Connection) -> tuple[int, int]:
    customer_id = seed_customer(conn, "ACME")
    return customer_id, seed_product(conn, customer_id, "SKU-1")


def evaluate(conn: sqlite3.Connection) -> dict:
    return sla_reports.evaluate_customer(conn, "ACME", start="2026-12-01", end="2026-12-31")


@pytest.mark.parametrize(
    ("otif_orders", "severity"),
    [(19, None), (18, "minor"), (17, "major"), (16, "critical")],
)
def test_otif_exact_threshold_and_severity_steps(
    sconn: sqlite3.Connection, otif_orders: int, severity: str | None
) -> None:
    """19/20 = 95.00% meets a 9500bp target; gaps of 5/10 points step severity."""
    customer_id, product_id = seed_customer_product(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=9500,
        excursion_tolerance_minutes=120,
    )
    for i in range(20):
        late = i >= otif_orders
        make_order(
            sconn,
            customer_id,
            product_id,
            f"ORD-{i:02d}",
            shipped_at="2026-12-11T09:00:00Z" if late else "2026-12-11T07:00:00Z",
        )
    result = evaluate(sconn)
    assert result["orders"]["otif_orders"] == otif_orders
    otif_breaches = [b for b in result["breaches"] if b["kind"] == "otif"]
    if severity is None:
        assert otif_breaches == []
        assert result["met"] is True
    else:
        assert [b["severity"] for b in otif_breaches] == [severity]


def test_lead_time_equality_is_on_time_one_second_late_is_not(
    sconn: sqlite3.Connection,
) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=0,
        excursion_tolerance_minutes=120,
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-EXACT",
        requested_ship_at="",
        shipped_at="2026-12-11T08:00:00Z",  # created + 24h exactly
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-LATE",
        requested_ship_at="",
        shipped_at="2026-12-11T08:00:01Z",
    )
    orders = evaluate(sconn)["orders"]
    assert orders["on_time_orders"] == 1
    assert orders["within_lead_orders"] == 1
    assert [row["reference"] for row in orders["late_orders"]] == ["ORD-LATE"]
    # One second late floors to zero whole late minutes but still breaches.
    assert orders["late_orders"][0]["late_minutes"] == 0


def test_promised_time_equality_is_on_time(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    make_order(sconn, customer_id, product_id, "ORD-1", shipped_at="2026-12-11T08:00:00Z")
    result = evaluate(sconn)
    orders = result["orders"]
    assert orders["on_time_orders"] == 1
    assert orders["late_orders"] == []
    # No service level configured: the fact shows, the verdict does not.
    assert result["status"] == "not_configured"
    assert result["met"] is None


def test_fill_rate_floors_and_overship_is_full(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=10000,
        excursion_tolerance_minutes=120,
    )
    make_order(sconn, customer_id, product_id, "ORD-SHORT", ordered=3, shipped=2)
    make_order(sconn, customer_id, product_id, "ORD-OVER", ordered=10, shipped=11)
    orders = evaluate(sconn)["orders"]
    assert orders["fill_rate_bp"] == 13 * 10000 // 13
    # The short order is not OTIF; the over-shipped one is full.
    assert orders["otif_orders"] == 1
    short_only = evaluate(sconn)["orders"]["ordered_units"]
    assert short_only == 13


def test_fill_rate_two_of_three_floors_to_6666(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    make_order(sconn, customer_id, product_id, "ORD-1", ordered=3, shipped=2)
    assert evaluate(sconn)["orders"]["fill_rate_bp"] == 6666


def seed_stocked_chamber(conn: sqlite3.Connection, customer_id: int, product_id: int) -> int:
    chamber_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, chamber_id, "A-01-1")
    lot_id = seed_lot(conn, product_id, "LOT-1", expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=50)
    return chamber_id


@pytest.mark.parametrize(
    ("minutes", "severity"),
    [(120, None), (121, "major"), (240, "major"), (241, "critical")],
)
def test_excursion_tolerance_equality_and_double_step(
    sconn: sqlite3.Connection, minutes: int, severity: str | None
) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    chamber_id = seed_stocked_chamber(sconn, customer_id, product_id)
    sensor_id = seed_sensor(sconn, chamber_id)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        excursion_tolerance_minutes=120,
        otif_target_bp=0,
    )
    end_hour, end_minute = divmod(8 * 60 + minutes, 60)
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-12-15T08:00:00Z",
        ended_at=f"2026-12-15T{end_hour:02d}:{end_minute:02d}:00Z",
    )
    result = evaluate(sconn)
    assert result["excursion_exposure"]["exposure_minutes"] == minutes
    breaches = [b for b in result["breaches"] if b["kind"] == "excursion_exposure"]
    if severity is None:
        assert breaches == []
    else:
        assert [b["severity"] for b in breaches] == [severity]


def test_exposure_clipped_to_period_edges(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    chamber_id = seed_stocked_chamber(sconn, customer_id, product_id)
    sensor_id = seed_sensor(sconn, chamber_id)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        excursion_tolerance_minutes=0,
        otif_target_bp=0,
    )
    # Starts before the period, ends 90 minutes into it.
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-11-30T20:00:00Z",
        ended_at="2026-12-01T01:30:00Z",
    )
    # Starts 30 minutes before period end, ends after it.
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-12-31T23:30:00Z",
        ended_at="2027-01-02T00:00:00Z",
    )
    # Entirely outside the period: contributes nothing.
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-11-01T00:00:00Z",
        ended_at="2026-11-01T05:00:00Z",
    )
    exposure = evaluate(sconn)["excursion_exposure"]
    assert exposure["exposure_minutes"] == 120
    assert exposure["chambers"][0]["excursion_count"] == 2


def test_dispatched_period_membership_boundaries(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-FIRST",
        created_at="2026-11-30T08:00:00Z",
        requested_ship_at="2026-12-01T00:00:00Z",
        shipped_at="2026-12-01T00:00:00Z",
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-LAST",
        created_at="2026-12-31T00:00:00Z",
        requested_ship_at="2026-12-31T23:59:59Z",
        shipped_at="2026-12-31T23:59:59Z",
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-AFTER",
        created_at="2026-12-31T00:00:00Z",
        requested_ship_at="2027-01-01T00:00:00Z",
        shipped_at="2027-01-01T00:00:00Z",
    )
    assert evaluate(sconn)["orders"]["dispatched_orders"] == 2


def test_late_open_order_status_and_horizon_boundaries(sconn: sqlite3.Connection) -> None:
    customer_id, product_id = seed_customer_product(sconn)
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-LATE-OPEN",
        status="confirmed",
        requested_ship_at="2026-12-20T08:00:00Z",
        shipped_at="",
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-DRAFT",
        status="draft",
        requested_ship_at="2026-12-20T08:00:00Z",
        shipped_at="",
    )
    # Promised exactly at the period horizon: not yet late inside it.
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-AT-HORIZON",
        status="packed",
        requested_ship_at="2027-01-01T00:00:00Z",
        shipped_at="",
    )
    late = evaluate(sconn)["orders"]["late_open_orders"]
    assert [row["reference"] for row in late] == ["ORD-LATE-OPEN"]


@pytest.mark.parametrize(
    ("text", "bp"),
    [
        ("0", 0),
        ("0.01", 1),
        ("0.1", 10),
        ("95", 9500),
        ("99.99", 9999),
        ("100", 10000),
        ("100.00", 10000),
    ],
)
def test_parse_percent_bp_boundaries(text: str, bp: int) -> None:
    assert sla.parse_percent_bp(text) == bp


@pytest.mark.parametrize("text", ["100.01", "-1", "95.555", "95%", "", "1e2", ".5"])
def test_parse_percent_bp_rejects_out_of_range(text: str) -> None:
    with pytest.raises(ValidationError):
        sla.parse_percent_bp(text)


def test_period_bounds_half_open_and_max_span() -> None:
    first, last, start_ts, end_ts = sla.period_bounds("2026-12-31", "2026-12-31")
    assert (first, last) == (date(2026, 12, 31), date(2026, 12, 31))
    assert start_ts == "2026-12-31T00:00:00Z"
    assert end_ts == "2027-01-01T00:00:00Z"
    start = date(2026, 1, 1)
    ok_end = start + timedelta(days=sla.MAX_PERIOD_DAYS - 1)
    sla.period_bounds(start.isoformat(), ok_end.isoformat())
    with pytest.raises(ValidationError):
        sla.period_bounds(start.isoformat(), (ok_end + timedelta(days=1)).isoformat())


def test_service_level_value_bounds(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    level = sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=1,
        otif_target_bp=0,
        excursion_tolerance_minutes=0,
    )
    assert level["dispatch_lead_hours"] == 1
    level = sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=sla.MAX_LEAD_HOURS,
        otif_target_bp=10000,
        excursion_tolerance_minutes=sla.MAX_TOLERANCE_MINUTES,
    )
    assert level["otif_target"] == "100.00%"
    for kwargs in (
        {"dispatch_lead_hours": 0},
        {"dispatch_lead_hours": sla.MAX_LEAD_HOURS + 1},
        {"otif_target_bp": 10001},
        {"otif_target_bp": -1},
        {"excursion_tolerance_minutes": -1},
        {"excursion_tolerance_minutes": sla.MAX_TOLERANCE_MINUTES + 1},
    ):
        with pytest.raises(ValidationError):
            sla.set_service_level(sconn, "ACME", **kwargs)
