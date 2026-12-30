"""Adversarial review regression tests (round 2).

Each test pins a defect found by probing the round-1 services from the
outside: quarantined stock that allocation could still promise, lot
status laundering, import paths that bypassed service guards, CSV
formula injection on export, untyped crashes on hostile input, and
capacity/ledger invariants that sequences of legal calls could break.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from frostline import (
    catalog,
    chambers,
    counts,
    counts_damage,
    counts_expiry,
    inventory,
    locations,
    orders,
    orders_fulfilment,
    receiving,
)
from frostline.errors import (
    CapacityError,
    FrostlineError,
    InsufficientStockError,
    StateError,
    ValidationError,
)
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import format_date, today_utc
from frostline.transfer import export_csv, import_csv


def build_warehouse(conn: sqlite3.Connection) -> None:
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    chambers.create_chamber(
        conn,
        code="AM-01",
        name="Ambient 1",
        kind="ambient",
        temp_min_milli=5_000,
        temp_max_milli=25_000,
        target_milli=18_000,
    )
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-1", capacity_units=500)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2", capacity_units=500)
    locations.create_location(
        conn, chamber_code="FZ-01", code="Q-01", kind="quarantine", capacity_units=500
    )
    locations.create_location(conn, chamber_code="FZ-01", code="DOCK-1", kind="dock")
    locations.create_location(conn, chamber_code="AM-01", code="AM-A-1", capacity_units=500)
    catalog.create_customer(
        conn, code="ACME", name="Acme Foods", email="ops@acme.example", billing_terms_days=30
    )
    catalog.create_product(
        conn,
        customer_code="ACME",
        sku="PEAS",
        name="Frozen peas",
        temp_class="frozen",
        allowed_chamber_kinds=["freezer"],
        shelf_life_days=365,
        weight_grams=1000,
    )


def receive_lot(
    conn: sqlite3.Connection,
    *,
    lot_code: str = "LOT-1",
    qty: int = 100,
    location_code: str = "A-01-1",
    expiry_days: int = 300,
    reference: str = "RCV-1",
) -> dict:
    expiry = format_date(today_utc() + timedelta(days=expiry_days))
    receiving.create_receipt(
        conn,
        reference=reference,
        customer_code="ACME",
        lines=(
            ReceiptLineInput(sku="PEAS", lot_code=lot_code, expected_qty=qty, expiry_date=expiry),
        ),
    )
    receiving.arrive_receipt(conn, reference=reference)
    receiving.start_receiving(conn, reference=reference)
    line = receiving.get_receipt(conn, reference=reference)["lines"][0]
    receiving.receive_line(
        conn, reference=reference, line_id=line["id"], qty=qty, location_code=location_code
    )
    receiving.complete_receipt(conn, reference=reference)
    return inventory.find_lot(conn, customer_code="ACME", sku="PEAS", lot_code=lot_code)


# ---------------------------------------------------------------------------
# Allocation must not promise quarantined, dock, or non-active-chamber stock
# ---------------------------------------------------------------------------


def test_quarantined_units_are_not_allocated_or_planned(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=100)
    counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS:LOT-1",
        location_code="A-01-1",
        qty=40,
        reason="crushed cases",
    )
    # The lot stays 'available' (60 units remain at the pick face), but the
    # 40 quarantined units must be invisible to allocation and FEFO planning.
    availability = inventory.product_availability(conn, customer_code="ACME", sku="PEAS")
    assert availability["available_units"] == 60
    assert availability["quarantined_units"] == 40
    with pytest.raises(InsufficientStockError):
        inventory.plan_fefo(conn, customer_code="ACME", sku="PEAS", qty=80)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 80)])
    with pytest.raises(InsufficientStockError):
        orders.confirm_order(conn, "ORD-1")
    orders.create_order(conn, customer_code="ACME", reference="ORD-2", lines=[("PEAS", 60)])
    confirmed = orders.confirm_order(conn, "ORD-2")
    allocated_locations = {
        alloc["location_code"] for line in confirmed["lines"] for alloc in line["allocations"]
    }
    assert allocated_locations == {"A-01-1"}


def test_dock_stock_is_not_allocated(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = inventory.create_lot(
        conn,
        customer_code="ACME",
        sku="PEAS",
        lot_code="LOT-DOCK",
        expiry_date=format_date(today_utc() + timedelta(days=90)),
    )
    inventory.add_stock(conn, lot_id=lot["id"], location_code="DOCK-1", qty=50)
    with pytest.raises(InsufficientStockError):
        inventory.plan_fefo(conn, customer_code="ACME", sku="PEAS", qty=10)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    with pytest.raises(InsufficientStockError):
        orders.confirm_order(conn, "ORD-1")


def test_stock_in_maintenance_chamber_is_not_allocated(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=50)
    chambers.update_chamber(conn, "FZ-01", status="maintenance")
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    with pytest.raises(InsufficientStockError):
        orders.confirm_order(conn, "ORD-1")


def test_pick_refused_after_lot_expires(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=50, expiry_days=1)
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocation = confirmed["lines"][0]["allocations"][0]
    sweep = counts_expiry.expiry_sweep(conn, as_of=today_utc() + timedelta(days=2))
    assert sweep["reserved_red_flags"]
    with pytest.raises(StateError):
        orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation["id"])


def test_cancel_return_cannot_overfill_location(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="SMALL-1", capacity_units=10)
    receive_lot(conn, qty=10, location_code="SMALL-1")
    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS", 10)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocation = confirmed["lines"][0]["allocations"][0]
    orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=allocation["id"])
    # The slot is refilled while the pallet is staged.
    lot = inventory.find_lot(conn, customer_code="ACME", sku="PEAS", lot_code="LOT-1")
    inventory.add_stock(conn, lot_id=lot["id"], location_code="SMALL-1", qty=10)
    with pytest.raises(CapacityError):
        orders_fulfilment.cancel_order(conn, "ORD-1")
    assert orders.get_order(conn, "ORD-1")["status"] == "picking"
    assert inventory.location_stock(conn, location_code="SMALL-1")["used_units"] == 10


# ---------------------------------------------------------------------------
# Lot status laundering
# ---------------------------------------------------------------------------


def test_damaged_lot_cannot_be_laundered_back_to_available(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = receive_lot(conn, qty=10)
    inventory.set_lot_status(conn, lot_id=lot["id"], status="damaged", reason="temperature abuse")
    inventory.set_lot_status(conn, lot_id=lot["id"], status="quarantine", reason="investigate")
    with pytest.raises(StateError):
        inventory.set_lot_status(conn, lot_id=lot["id"], status="available", reason="looks fine")


def test_expired_lot_cannot_be_laundered_back_to_available(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = receive_lot(conn, qty=10, expiry_days=1)
    counts_expiry.expiry_sweep(conn, as_of=today_utc() + timedelta(days=2))
    inventory.set_lot_status(conn, lot_id=lot["id"], status="quarantine", reason="segregate")
    with pytest.raises(StateError):
        inventory.set_lot_status(conn, lot_id=lot["id"], status="available", reason="looks fine")


def test_quarantine_release_via_status_blocked_by_open_damage(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    lot = receive_lot(conn, qty=10)
    counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS:LOT-1",
        location_code="A-01-1",
        qty=10,
        reason="crushed cases",
    )
    assert inventory.get_lot(conn, lot_id=lot["id"])["status"] == "quarantine"
    with pytest.raises(StateError):
        inventory.set_lot_status(conn, lot_id=lot["id"], status="available", reason="skip process")


def test_release_quarantine_rejects_incompatible_chamber(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=10)
    event = counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS:LOT-1",
        location_code="A-01-1",
        qty=10,
        reason="suspect seal",
    )
    counts_damage.resolve_damage_event(conn, event["id"], note="seal intact")
    with pytest.raises(FrostlineError):
        counts_damage.release_quarantine(
            conn,
            lot_reference="ACME:PEAS:LOT-1",
            reason="cleared",
            to_location_code="AM-A-1",  # ambient chamber, frozen goods
        )


# ---------------------------------------------------------------------------
# Counts cannot break capacity or temperature rules
# ---------------------------------------------------------------------------


def test_count_variance_cannot_overfill_location(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="SMALL-1", capacity_units=10)
    receive_lot(conn, qty=10, location_code="SMALL-1")
    started = counts.start_count(conn, location_code="SMALL-1")
    counts.record_count_line(conn, started["id"], lot_reference="LOT-1", counted_qty=15)
    with pytest.raises(CapacityError):
        counts.complete_count(conn, started["id"])
    assert inventory.location_stock(conn, location_code="SMALL-1")["used_units"] == 10


def test_count_found_lot_must_match_chamber_temperature(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=10)
    started = counts.start_count(conn, location_code="AM-A-1")
    counts.record_count_line(conn, started["id"], lot_reference="LOT-1", counted_qty=5)
    with pytest.raises(FrostlineError):
        counts.complete_count(conn, started["id"])


# ---------------------------------------------------------------------------
# CSV import must respect the same guards as the services
# ---------------------------------------------------------------------------


def test_import_location_cannot_shrink_capacity_below_occupancy(
    conn: sqlite3.Connection,
) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=50)
    summary = import_csv(
        conn,
        "locations",
        "code,chamber_code,kind,capacity_units,status\nA-01-1,FZ-01,pallet,10,active\n",
    )
    assert summary["errors"]
    assert locations.get_location(conn, "A-01-1")["capacity_units"] == 500


def test_import_location_cannot_move_chamber_or_block_with_stock(
    conn: sqlite3.Connection,
) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=50)
    moved = import_csv(
        conn,
        "locations",
        "code,chamber_code,kind,capacity_units,status\nA-01-1,AM-01,pallet,500,active\n",
    )
    assert moved["errors"]
    blocked = import_csv(
        conn,
        "locations",
        "code,chamber_code,kind,capacity_units,status\nA-01-1,FZ-01,pallet,500,blocked\n",
    )
    assert blocked["errors"]
    location = locations.get_location(conn, "A-01-1")
    assert location["chamber_code"] == "FZ-01"
    assert location["status"] == "active"


def test_import_product_cannot_change_temp_class_with_stock(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_lot(conn, qty=50)
    summary = import_csv(
        conn,
        "products",
        "customer_code,sku,name,temp_class\nACME,PEAS,Frozen peas,ambient\n",
    )
    assert summary["errors"]
    assert catalog.get_product(conn, "ACME", "PEAS")["temp_class"] == "frozen"


def test_import_customer_cannot_resurrect_closed_customer(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    catalog.set_customer_status(conn, "ACME", "closed")
    summary = import_csv(
        conn,
        "customers",
        "code,name,status\nACME,Acme Foods,active\n",
    )
    assert summary["errors"]
    assert catalog.get_customer(conn, "ACME")["status"] == "closed"


def test_import_stock_rejects_wrong_temperature_chamber(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    summary = import_csv(
        conn,
        "stock",
        "customer_code,sku,lot_code,location_code,qty_units,expiry_date\n"
        f"ACME,PEAS,LOT-X,AM-A-1,10,{format_date(today_utc() + timedelta(days=90))}\n",
        entry_kind="opening",
        authorization_number="OPEN-X1",
    )
    assert summary["errors"]
    assert summary["created"] == 0


def test_import_stock_rejects_expired_lot(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    summary = import_csv(
        conn,
        "stock",
        "customer_code,sku,lot_code,location_code,qty_units,expiry_date\n"
        f"ACME,PEAS,LOT-X,A-01-1,10,{format_date(today_utc() - timedelta(days=1))}\n",
        entry_kind="opening",
        authorization_number="OPEN-X2",
    )
    assert summary["errors"]
    assert summary["created"] == 0


def test_import_rejects_duplicate_header_and_extra_fields(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    with pytest.raises(ValidationError):
        import_csv(conn, "customers", "code,code,name\nACME,ACME,Acme\n")
    summary = import_csv(conn, "customers", "code,name\nBETA,Beta Foods,unexpected-extra\n")
    assert summary["errors"]
    assert [c["code"] for c in catalog.list_customers(conn)] == ["ACME"]


def test_import_oversized_field_is_a_typed_error(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    huge_name = "x" * 200_000
    with pytest.raises(ValidationError):
        import_csv(conn, "customers", f"code,name\nBETA,{huge_name}\n")


def test_export_neutralizes_spreadsheet_formulas(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    catalog.create_customer(conn, code="EVIL", name="=2+2+cmd|' /C calc'!A0", billing_terms_days=30)
    catalog.create_customer(conn, code="PLUS", name="+2+2", billing_terms_days=30)
    catalog.create_customer(conn, code="AT", name="@SUM(1+1)", billing_terms_days=30)
    text = export_csv(conn, "customers")
    assert "'=2+2" in text
    assert "'+2+2" in text
    assert "'@SUM" in text
    # The dangerous forms must not appear as bare cell starts.
    for line in text.splitlines()[1:]:
        for cell in line.split(","):
            assert not cell.startswith(("=", "+", "@"))
