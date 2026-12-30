"""Cross-module integration: one warehouse day, end to end.

These tests drive the public service APIs of every module against one
database the way an operator would, and then check the invariants that
only hold if the modules agree with each other: the movement ledger
reconciles with stock positions, FEFO picks the shortest-dated lot,
and storage billing charges for the units that were actually stored.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import (
    billing,
    billing_invoices,
    catalog,
    chambers,
    counts,
    counts_damage,
    inventory,
    locations,
    orders,
    orders_fulfilment,
    receiving,
)
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import format_date, today_utc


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
    # The operator states each slot kind; putaway never guesses it.
    locations.create_location(
        conn,
        chamber_code="FZ-01",
        code="A-01-1",
        kind="pallet",
        aisle="A",
        rack="01",
        level="1",
        capacity_units=500,
    )
    locations.create_location(
        conn,
        chamber_code="FZ-01",
        code="A-01-2",
        kind="pallet",
        aisle="A",
        rack="01",
        level="2",
        capacity_units=500,
    )
    locations.create_location(
        conn, chamber_code="FZ-01", code="Q-01", kind="quarantine", capacity_units=100
    )
    catalog.create_customer(
        conn, code="ACME", name="Acme Foods", email="ops@acme.example", billing_terms_days=30
    )
    # Allowed chamber kinds come from the product specification; a
    # product whose kinds were never stated is refused at putaway.
    catalog.create_product(
        conn,
        customer_code="ACME",
        sku="PEAS-1KG",
        name="Frozen peas 1kg",
        temp_class="frozen",
        allowed_chamber_kinds=["freezer"],
        shelf_life_days=365,
        weight_grams=1000,
    )


def receive_two_lots(conn: sqlite3.Connection) -> None:
    """100 units in two lots; LOT-EARLY expires sooner than LOT-LATE."""
    today = today_utc()
    receiving.create_receipt(
        conn,
        reference="RCV-1",
        customer_code="ACME",
        lines=(
            ReceiptLineInput(
                sku="PEAS-1KG",
                lot_code="LOT-LATE",
                expected_qty=60,
                expiry_date=format_date(today + timedelta(days=300)),
            ),
            ReceiptLineInput(
                sku="PEAS-1KG",
                lot_code="LOT-EARLY",
                expected_qty=40,
                expiry_date=format_date(today + timedelta(days=30)),
            ),
        ),
    )
    receiving.arrive_receipt(conn, reference="RCV-1", dock_door="D3")
    receiving.start_receiving(conn, reference="RCV-1")
    receipt = receiving.get_receipt(conn, reference="RCV-1")
    lines = {line["lot_code"]: line for line in receipt["lines"]}
    receiving.receive_line(
        conn,
        reference="RCV-1",
        line_id=lines["LOT-LATE"]["id"],
        qty=60,
        location_code="A-01-1",
    )
    receiving.receive_line(
        conn,
        reference="RCV-1",
        line_id=lines["LOT-EARLY"]["id"],
        qty=40,
        location_code="A-01-2",
    )
    completed = receiving.complete_receipt(conn, reference="RCV-1")
    assert completed["status"] == "completed"


def test_full_day_receive_order_ship_bill(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_two_lots(conn)

    orders.create_order(conn, customer_code="ACME", reference="ORD-1", lines=[("PEAS-1KG", 50)])
    confirmed = orders.confirm_order(conn, "ORD-1")
    allocations = [alloc for line in confirmed["lines"] for alloc in line["allocations"]]
    # FEFO: all 40 of the early lot first, then 10 of the late lot.
    by_lot = {alloc["lot_code"]: alloc["qty_units"] for alloc in allocations}
    assert by_lot == {"LOT-EARLY": 40, "LOT-LATE": 10}

    for alloc in allocations:
        orders_fulfilment.pick_allocation(conn, "ORD-1", allocation_id=alloc["id"])
    orders_fulfilment.pack_order(conn, "ORD-1")
    shipped = orders_fulfilment.ship_order(conn, "ORD-1", carrier="ColdHaul", tracking="CH-9")
    assert shipped["status"] == "shipped"

    # The ledger must reconcile exactly with stock positions.
    verification = inventory.verify_inventory(conn)
    assert verification["ok"], verification["drifted"]

    # Billing for today: 100 received, 50 picked and shipped the same
    # day, so end-of-day stored units are 50 and unit-days are 50.
    today = format_date(today_utc())
    billing.create_rate_card(
        conn,
        name="Standard",
        effective_from=today,
        customer_code="ACME",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        # The contract states no minimum charge per invoice.
        min_charge_cents=0,
        tax_rate_bps=1000,
    )
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start=today, period_end=today
    )
    kinds = {line["kind"]: line["amount_cents"] for line in invoice["lines"]}
    assert kinds == {
        "storage": 50 * 10,
        "receiving": 100 * 50,
        "picking": 50 * 30,
        "shipping": 500,
    }
    assert invoice["subtotal_cents"] == 500 + 5000 + 1500 + 500
    assert invoice["tax_cents"] == 750
    assert invoice["total_cents"] == 8250


def test_damage_count_and_ledger_stay_consistent(conn: sqlite3.Connection) -> None:
    build_warehouse(conn)
    receive_two_lots(conn)

    # Damage 5 units of the late lot into quarantine.
    event = counts_damage.report_damage(
        conn,
        lot_reference="ACME:PEAS-1KG:LOT-LATE",
        location_code="A-01-1",
        qty=5,
        reason="crushed cases",
    )
    assert event["quarantine_location_code"] == "Q-01"

    # Cycle-count the early lot location and find 2 units missing.
    started = counts.start_count(conn, location_code="A-01-2", counted_by="sam")
    count_lines = started["lines"]
    assert len(count_lines) == 1
    counts.record_count_line(conn, started["id"], lot_reference="LOT-EARLY", counted_qty=38)
    completed = counts.complete_count(conn, started["id"])
    assert completed["status"] == "completed"

    verification = inventory.verify_inventory(conn)
    assert verification["ok"], verification["drifted"]

    # Stored units for billing: 100 - 2 count shortage = 98 (quarantined
    # units are still stored and still billed).
    today = format_date(today_utc())
    accrual = billing.storage_accrual(
        conn, customer_code="ACME", period_start=today, period_end=today
    )
    assert accrual["unit_days"] == 98
