"""Inventory service tests: availability, FEFO planning, and the ledger."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import inventory
from frostline.errors import (
    InsufficientStockError,
    ValidationError,
)
from frostline.timeutil import today_utc
from inventory_helpers import TODAY, make_lot, seeded

__all__ = ["seeded"]

# --- availability and FEFO --------------------------------------------------


def test_product_and_customer_availability(seeded: sqlite3.Connection) -> None:
    good = make_lot(seeded, "GOOD")
    held = make_lot(seeded, "HELD")
    inventory.add_stock(seeded, lot_id=good["id"], location_code="FZ-A01", qty=50)
    inventory.add_stock(seeded, lot_id=held["id"], location_code="Q-01", qty=20)
    inventory.set_lot_status(seeded, lot_id=held["id"], status="quarantine")
    inventory.reserve_units(seeded, lot_id=good["id"], location_code="FZ-A01", qty=12)
    milk = make_lot(seeded, "MILK-1", sku="MILK", expiry="2027-01-05")
    inventory.add_stock(seeded, lot_id=milk["id"], location_code="CH-A01", qty=8)

    peas = inventory.product_availability(seeded, customer_code="ACME", sku="PEAS")
    assert peas["on_hand_units"] == 70
    assert peas["reserved_units"] == 12
    assert peas["available_units"] == 38
    assert peas["quarantined_units"] == 20
    assert len(peas["lots"]) == 2

    customer = inventory.customer_availability(seeded, customer_code="ACME")
    assert customer["totals"]["on_hand_units"] == 78
    assert customer["totals"]["available_units"] == 46
    skus = {entry["sku"] for entry in customer["products"]}
    assert skus == {"PEAS", "MILK", "OLD"}


def test_location_stock_reports_capacity_use(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A02", qty=7)
    result = inventory.location_stock(seeded, location_code="FZ-A02")
    assert result["used_units"] == 7
    assert result["free_units"] == 3
    assert result["positions"][0]["lot_code"] == "LOT-1"
    dock = inventory.location_stock(seeded, location_code="DOCK-1")
    assert dock["free_units"] is None


def test_list_stock_filters_and_empty_positions(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=10)
    inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="FZ-A01",
        to_location_code="FZ-A02",
        qty=10,
    )
    visible = inventory.list_stock(seeded, customer_code="ACME", sku="PEAS")
    assert [row["location_code"] for row in visible] == ["FZ-A02"]
    everything = inventory.list_stock(seeded, lot_id=lot["id"], include_empty=True)
    assert {row["location_code"] for row in everything} == {"FZ-A01", "FZ-A02"}
    by_chamber = inventory.list_stock(seeded, chamber_code="FZ-01")
    assert len(by_chamber) == 1
    assert inventory.list_stock(seeded, chamber_code="CH-01") == []


def test_plan_fefo_orders_by_expiry_and_skips_unusable(
    seeded: sqlite3.Connection,
) -> None:
    late = make_lot(seeded, "LATE", expiry="2027-09-01", received="2026-11-01")
    early = make_lot(seeded, "EARLY", expiry="2027-02-01", received="2026-12-10")
    undated = make_lot(seeded, "UNDATED", expiry="", received="2026-10-01")
    stale = make_lot(seeded, "STALE", expiry="2026-12-20", received="2026-09-01")
    held = make_lot(seeded, "HELD", expiry="2027-01-01", received="2026-12-01")
    for lot, qty in ((late, 40), (early, 30), (undated, 25)):
        inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=qty)
    inventory.add_stock(seeded, lot_id=stale["id"], location_code="Q-01", qty=99)
    inventory.add_stock(seeded, lot_id=held["id"], location_code="Q-01", qty=99)
    inventory.set_lot_status(seeded, lot_id=held["id"], status="quarantine")
    inventory.reserve_units(seeded, lot_id=early["id"], location_code="FZ-A01", qty=10)

    plan = inventory.plan_fefo(seeded, customer_code="ACME", sku="PEAS", qty=60, today=TODAY)
    assert [(line["lot_code"], line["qty_units"]) for line in plan["lines"]] == [
        ("EARLY", 20),
        ("LATE", 40),
    ]
    assert plan["allocated_units"] == 60
    assert plan["shortfall_units"] == 0
    # Planning is pure: nothing was reserved or moved.
    assert (
        inventory.product_availability(seeded, customer_code="ACME", sku="PEAS")["reserved_units"]
        == 10
    )


def test_plan_fefo_tie_breaks_and_expiry_day_is_usable(
    seeded: sqlite3.Connection,
) -> None:
    second = make_lot(seeded, "SECOND", expiry="2026-12-26", received="2026-12-05")
    first = make_lot(seeded, "FIRST", expiry="2026-12-26", received="2026-12-01")
    inventory.add_stock(seeded, lot_id=second["id"], location_code="FZ-A01", qty=10)
    inventory.add_stock(seeded, lot_id=first["id"], location_code="FZ-A01", qty=10)
    plan = inventory.plan_fefo(seeded, customer_code="ACME", sku="PEAS", qty=15, today=TODAY)
    assert [(line["lot_code"], line["qty_units"]) for line in plan["lines"]] == [
        ("FIRST", 10),
        ("SECOND", 5),
    ]


def test_plan_fefo_shortfall_handling(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=12)
    with pytest.raises(InsufficientStockError, match="requested 20, available 12"):
        inventory.plan_fefo(seeded, customer_code="ACME", sku="PEAS", qty=20, today=TODAY)
    partial = inventory.plan_fefo(
        seeded,
        customer_code="ACME",
        sku="PEAS",
        qty=20,
        today=TODAY,
        allow_partial=True,
    )
    assert partial["allocated_units"] == 12
    assert partial["shortfall_units"] == 8
    with pytest.raises(ValidationError):
        inventory.plan_fefo(seeded, customer_code="ACME", sku="PEAS", qty=0)


def test_expiry_report(seeded: sqlite3.Connection) -> None:
    soon = make_lot(seeded, "SOON", expiry="2027-01-10")
    gone = make_lot(seeded, "GONE", expiry="2026-12-01")
    far = make_lot(seeded, "FAR", expiry="2028-01-01")
    empty_gone = make_lot(seeded, "EMPTY", expiry="2026-11-01", received="2026-10-01")
    inventory.add_stock(seeded, lot_id=soon["id"], location_code="FZ-A01", qty=15)
    inventory.add_stock(seeded, lot_id=gone["id"], location_code="FZ-A01", qty=6)
    inventory.add_stock(seeded, lot_id=far["id"], location_code="FZ-A01", qty=9)
    assert empty_gone["on_hand_units"] == 0
    report = inventory.expiry_report(seeded, within_days=30, today=TODAY)
    assert [entry["lot_code"] for entry in report["expiring"]] == ["SOON"]
    assert report["expiring"][0]["days_to_expiry"] == 15
    assert report["expiring_units"] == 15
    assert [entry["lot_code"] for entry in report["expired"]] == ["GONE"]
    assert report["expired"][0]["days_to_expiry"] == -25
    assert report["expired_units"] == 6


# --- ledger -----------------------------------------------------------------


def test_list_movements_filters(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="DOCK-1", qty=30)
    inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="DOCK-1",
        to_location_code="FZ-A01",
        qty=30,
    )
    inventory.remove_stock(
        seeded,
        lot_id=lot["id"],
        location_code="FZ-A01",
        qty=5,
        kind="damage",
        note="forklift puncture",
    )
    all_rows = inventory.list_movements(seeded, customer_code="ACME", sku="PEAS")
    assert len(all_rows) == 4
    assert all_rows[0]["kind"] == "damage"  # newest first
    at_dock = inventory.list_movements(seeded, location_code="DOCK-1")
    assert len(at_dock) == 3  # receive plus both move legs touch the dock
    # Movements are stamped with the real clock, unlike the fixed
    # TODAY reference the expiry logic above is judged against.
    real_today = today_utc().isoformat()
    today_rows = inventory.list_movements(seeded, date_from=real_today, date_to=real_today)
    assert len(today_rows) == 4
    past_rows = inventory.list_movements(seeded, date_from="2020-01-01", date_to="2020-12-31")
    assert past_rows == []
    with pytest.raises(ValidationError, match="after date to"):
        inventory.list_movements(seeded, date_from="2027-01-02", date_to="2027-01-01")


def test_verify_detects_drift(seeded: sqlite3.Connection) -> None:
    lot = make_lot(seeded)
    inventory.add_stock(seeded, lot_id=lot["id"], location_code="FZ-A01", qty=40)
    inventory.move_stock(
        seeded,
        lot_id=lot["id"],
        from_location_code="FZ-A01",
        to_location_code="FZ-A02",
        qty=10,
    )
    assert inventory.verify_inventory(seeded) == {
        "ok": True,
        "lots_checked": 1,
        "lots_with_drift": 0,
        "drifted": [],
    }
    # Simulate stock changed behind the ledger's back.
    seeded.execute(
        "UPDATE stock SET qty_units = qty_units - 3 WHERE lot_id = ? AND location_id = 1",
        (lot["id"],),
    )
    seeded.commit()
    result = inventory.verify_lot(seeded, lot_id=lot["id"])
    assert not result["ok"]
    drifted = [loc for loc in result["locations"] if loc["drift_units"] != 0]
    assert drifted == [
        {
            "location_id": 1,
            "location_code": "FZ-A01",
            "expected_units": 30,
            "actual_units": 27,
            "drift_units": -3,
        }
    ]
    summary = inventory.verify_inventory(seeded)
    assert summary["lots_with_drift"] == 1
