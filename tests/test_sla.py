"""Service tests for customer SLA levels, evaluation, and portal bundles."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import sla, sla_reports
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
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

PERIOD = {"start": "2026-12-01", "end": "2026-12-31"}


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
) -> int:
    cursor = conn.execute(
        "INSERT INTO orders (customer_id, reference, status, requested_ship_at, "
        "shipped_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, reference, status, requested_ship_at, shipped_at, created_at),
    )
    order_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, ?, ?, ?)",
        (order_id, product_id, ordered, shipped, shipped),
    )
    conn.commit()
    return order_id


def seed_warehouse(conn: sqlite3.Connection) -> tuple[int, int, int, int]:
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "SKU-1")
    chamber_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, chamber_id, "A-01-1")
    lot_id = seed_lot(conn, product_id, "LOT-1", expiry_date="2027-06-01")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100, reserved=10)
    return customer_id, product_id, chamber_id, location_id


def test_schema_guard_is_typed(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME")
    # Migration may already create the table; drop to simulate older DB.
    conn.execute("DROP TABLE IF EXISTS customer_service_levels")
    conn.commit()
    with pytest.raises(DatabaseError):
        sla.get_service_level(conn, "ACME")
    apply_sla_schema(conn)
    apply_sla_schema(conn)
    assert sla.get_service_level(conn, "ACME")["configured"] is False


def test_unconfigured_customer_has_no_targets(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    level = sla.get_service_level(sconn, "acme")
    assert level["configured"] is False
    assert level["dispatch_lead_hours"] is None
    assert level["otif_target_bp"] is None
    assert level["otif_target"] is None
    assert level["excursion_tolerance_minutes"] is None
    assert sla.list_service_levels(sconn) == []


def test_set_partial_update_and_clear(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    created = sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=12,
        otif_target_bp=9750,
        excursion_tolerance_minutes=90,
        actor="sam",
    )
    assert created["configured"] is True
    assert created["otif_target"] == "97.50%"
    # A partial update of an existing level keeps the stored targets.
    updated = sla.set_service_level(sconn, "ACME", excursion_tolerance_minutes=60)
    assert updated["dispatch_lead_hours"] == 12
    assert updated["otif_target_bp"] == 9750
    assert updated["excursion_tolerance_minutes"] == 60
    assert [row["customer_code"] for row in sla.list_service_levels(sconn)] == ["ACME"]
    cleared = sla.clear_service_level(sconn, "ACME")
    assert cleared["configured"] is False
    assert cleared["dispatch_lead_hours"] is None
    assert cleared["otif_target_bp"] is None
    assert cleared["excursion_tolerance_minutes"] is None
    actions = [
        row[0]
        for row in sconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'customer' ORDER BY id"
        )
    ]
    assert actions == ["sla.set", "sla.set", "sla.clear"]


def test_first_set_requires_all_three_targets(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    with pytest.raises(ValidationError, match="all three targets must be stated"):
        sla.set_service_level(sconn, "ACME", otif_target_bp=9500)
    with pytest.raises(ValidationError, match="excursion_tolerance_minutes"):
        sla.set_service_level(sconn, "ACME", dispatch_lead_hours=12, otif_target_bp=9500)
    # A refused first set stores nothing and invents nothing.
    assert sla.get_service_level(sconn, "ACME")["configured"] is False
    assert sla.list_service_levels(sconn) == []


def test_set_validation_and_closed_customer(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    seed_customer(sconn, "GONE", status="closed")
    with pytest.raises(ValidationError):
        sla.set_service_level(sconn, "ACME", dispatch_lead_hours=0)
    with pytest.raises(ValidationError):
        sla.set_service_level(sconn, "ACME", otif_target_bp=10001)
    with pytest.raises(ValidationError):
        sla.set_service_level(sconn, "GONE", dispatch_lead_hours=12)
    with pytest.raises(NotFoundError):
        sla.set_service_level(sconn, "NOPE", dispatch_lead_hours=12)


@pytest.mark.parametrize(
    ("text", "bp"),
    [("95", 9500), ("95.5", 9550), ("95.55", 9555), ("100", 10000), ("0", 0)],
)
def test_parse_percent_bp(text: str, bp: int) -> None:
    assert sla.parse_percent_bp(text) == bp


@pytest.mark.parametrize("text", ["95.555", "101", "-1", "abc", ""])
def test_parse_percent_bp_rejects(text: str) -> None:
    with pytest.raises(ValidationError):
        sla.parse_percent_bp(text)


def test_evaluate_met(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=9500,
        excursion_tolerance_minutes=120,
    )
    make_order(sconn, customer_id, product_id, "ORD-1")
    make_order(sconn, customer_id, product_id, "ORD-2", shipped_at="2026-12-11T08:00:00Z")
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["met"] is True
    assert result["status"] == "met"
    assert result["orders"]["dispatched_orders"] == 2
    assert result["orders"]["otif_bp"] == 10000
    assert result["orders"]["fill_rate_bp"] == 10000
    assert result["breaches"] == []


def test_evaluate_otif_and_fill_breach(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=9500,
        excursion_tolerance_minutes=120,
    )
    make_order(sconn, customer_id, product_id, "ORD-1")
    # Late and short: OTIF 1/2 = 50%, fill 15/20 = 75%.
    make_order(
        sconn, customer_id, product_id, "ORD-2", shipped_at="2026-12-12T08:00:00Z", shipped=5
    )
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["met"] is False
    assert result["orders"]["otif_bp"] == 5000
    assert result["orders"]["fill_rate_bp"] == 7500
    assert result["orders"]["late_orders"][0]["late_minutes"] == 1440
    breach = result["breaches"][0]
    assert breach["kind"] == "otif"
    assert breach["severity"] == "critical"


def test_promised_falls_back_to_lead_hours(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=12,
        otif_target_bp=0,
        excursion_tolerance_minutes=120,
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-1",
        requested_ship_at="",
        shipped_at="2026-12-10T19:00:00Z",
    )
    make_order(
        sconn,
        customer_id,
        product_id,
        "ORD-2",
        requested_ship_at="",
        shipped_at="2026-12-10T21:00:00Z",
    )
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["orders"]["on_time_orders"] == 1
    assert result["orders"]["within_lead_orders"] == 1


def test_late_open_order_breach(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=9500,
        excursion_tolerance_minutes=120,
    )
    make_order(sconn, customer_id, product_id, "ORD-9", status="picking", shipped_at="", shipped=0)
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    kinds = [b["kind"] for b in result["breaches"]]
    assert "late_open_order" in kinds
    assert result["orders"]["dispatched_orders"] == 0
    assert result["orders"]["otif_bp"] is None


def test_unconfigured_customer_is_not_judged(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    # Late and short against its promised time, plus a late open order:
    # with no configured targets none of it is a breach or a verdict.
    make_order(
        sconn, customer_id, product_id, "ORD-1", shipped_at="2026-12-20T08:00:00Z", shipped=1
    )
    make_order(sconn, customer_id, product_id, "ORD-2", status="picking", shipped_at="", shipped=0)
    # No promised time and no contracted lead: punctuality is unjudged.
    make_order(sconn, customer_id, product_id, "ORD-3", requested_ship_at="")
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["configured"] is False
    assert result["status"] == "not_configured"
    assert result["met"] is None
    assert result["breaches"] == []
    assert result["breach_count"] == 0
    assert result["service_level"]["otif_target"] is None
    assert result["orders"]["dispatched_orders"] == 2
    assert result["orders"]["promised_orders"] == 1
    assert result["orders"]["within_lead_orders"] is None
    assert result["orders"]["within_lead_bp"] is None
    assert [row["reference"] for row in result["orders"]["late_orders"]] == ["ORD-1"]


def test_excursion_exposure_breach(sconn: sqlite3.Connection) -> None:
    _, _, chamber_id, _ = seed_warehouse(sconn)
    sensor_id = seed_sensor(sconn, chamber_id)
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=9500,
        excursion_tolerance_minutes=60,
    )
    # 3 hours inside the period, clipped at period start for the second.
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-12-05T00:00:00Z",
        ended_at="2026-12-05T03:00:00Z",
    )
    seed_excursion(
        sconn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-11-30T23:00:00Z",
        ended_at="2026-12-01T01:00:00Z",
    )
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["excursion_exposure"]["exposure_minutes"] == 240
    assert result["excursion_exposure"]["exposed_units"] == 100
    breach = next(b for b in result["breaches"] if b["kind"] == "excursion_exposure")
    assert breach["severity"] == "critical"


def test_exposure_ignores_chambers_without_customer_stock(
    sconn: sqlite3.Connection,
) -> None:
    seed_warehouse(sconn)
    other_chamber = seed_chamber(sconn, "FZ-02")
    sensor_id = seed_sensor(sconn, other_chamber)
    seed_excursion(
        sconn,
        other_chamber,
        sensor_id,
        status="resolved",
        started_at="2026-12-05T00:00:00Z",
        ended_at="2026-12-05T05:00:00Z",
    )
    result = sla_reports.evaluate_customer(sconn, "ACME", **PERIOD)
    assert result["excursion_exposure"]["exposure_minutes"] == 0


def test_breach_report_across_customers(sconn: sqlite3.Connection) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    seed_customer(sconn, "BETA")
    seed_customer(sconn, "GONE", status="closed")
    sla.set_service_level(
        sconn,
        "ACME",
        dispatch_lead_hours=24,
        otif_target_bp=10000,
        excursion_tolerance_minutes=120,
    )
    make_order(sconn, customer_id, product_id, "ORD-1", shipped_at="2026-12-12T08:00:00Z")
    report = sla_reports.breach_report(sconn, **PERIOD)
    # BETA has no service level: counted separately, never as met.
    assert report["customers_total"] == 2
    assert report["customers_evaluated"] == 1
    assert report["customers_met"] == 0
    assert report["customers_not_configured"] == 1
    assert report["breaches"][0]["customer_code"] == "ACME"
    full = sla_reports.breach_report(sconn, only_breaches=False, **PERIOD)
    assert len(full["evaluations"]) == 2
    beta = next(e for e in full["evaluations"] if e["customer_code"] == "BETA")
    assert beta["status"] == "not_configured"
    assert beta["met"] is None
    assert beta["breaches"] == []


def test_period_validation(sconn: sqlite3.Connection) -> None:
    seed_customer(sconn, "ACME")
    with pytest.raises(ValidationError):
        sla_reports.evaluate_customer(sconn, "ACME", start="2026-12-31", end="2026-12-01")


def test_portal_bundle_and_verify(sconn: sqlite3.Connection, tmp_path: Path) -> None:
    customer_id, product_id, _, _ = seed_warehouse(sconn)
    make_order(sconn, customer_id, product_id, "ORD-1")
    make_order(
        sconn, customer_id, product_id, "ORD-2", status="confirmed", shipped_at="", shipped=0
    )
    sconn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, "
        "period_end, total_cents, paid_cents, created_at) VALUES "
        "(?, 'INV-2026-0001', 'issued', '2026-12-01', '2026-12-31', 11000, "
        "1000, '2026-12-26T00:00:00Z')",
        (customer_id,),
    )
    sconn.commit()
    out = tmp_path / "portal-acme"
    result = sla_reports.export_portal_bundle(sconn, "ACME", out, **PERIOD)
    names = {entry["name"] for entry in result["files"]}
    assert names == {
        "portal.json",
        "stock.csv",
        "open_orders.csv",
        "invoices.csv",
        "sla_summary.csv",
    }
    document = json.loads((out / "portal.json").read_text(encoding="utf-8"))
    assert document["customer"]["code"] == "ACME"
    # No service level was set, so the bundle carries no verdict.
    assert document["service_level"]["configured"] is False
    assert document["service_level"]["otif_target_bp"] is None
    assert document["sla_evaluation"]["status"] == "not_configured"
    assert document["sla_evaluation"]["met"] is None
    assert document["stock"][0]["available_units"] == 90
    assert document["invoices"][0]["balance_cents"] == 10000
    assert "ORD-2" in (out / "open_orders.csv").read_text(encoding="utf-8")
    verified = sla_reports.verify_portal_bundle(out)
    assert verified["ok"] is True
    assert verified["files_checked"] == 5
    with pytest.raises(ConflictError):
        sla_reports.export_portal_bundle(sconn, "ACME", out, **PERIOD)
    sla_reports.export_portal_bundle(sconn, "ACME", out, overwrite=True, **PERIOD)
    (out / "stock.csv").write_text("tampered\n", encoding="utf-8")
    tampered = sla_reports.verify_portal_bundle(out)
    assert tampered["ok"] is False
    assert any("stock.csv" in problem for problem in tampered["problems"])
    actions = [
        row[0]
        for row in sconn.execute("SELECT action FROM audit_log WHERE action = 'portal.export'")
    ]
    assert len(actions) == 2
