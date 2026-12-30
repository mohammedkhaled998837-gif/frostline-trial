"""Typed event times must not strand or pre-spend money.

Hand money: November storage is 10 units x 30 days x 10 cents plus
10 x 50 cents receiving = 3500 cents. A truck departing 35 minutes
late at 85 cents/minute owes 2975 cents and a 40-unit tempering job
at 12 cents/unit-hour for 3 started hours owes 1440 cents; both
events are typed into the already-billed November period, so the
December invoice must carry them forward: December storage
10 x 31 x 10 = 3100, plus 2975 plus 1440 = 7515 cents, tax-free.
"""

from __future__ import annotations

import copy
import sqlite3
from typing import Any

import pytest

from frostline import (
    assets,
    billing,
    billing_extras,
    billing_invoices,
    dock,
    interchange,
    sites,
    tempering,
)
from frostline import db as db_module
from frostline.billing_extras_apply import apply_credit
from frostline.billing_extras_settle import refund_credit
from frostline.detention_billing import assign_detention_customer
from frostline.errors import ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

FUTURE = "2999-01-15T00:00:00Z"


def seed_warehouse(conn: sqlite3.Connection) -> int:
    seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "A-01-1")
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    billing.create_rate_card(
        conn,
        name="Standard",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=0,
    )
    return lot_id


def seed_detention_and_tempering(
    conn: sqlite3.Connection, lot_id: int, *, day: str = "2026-11-15", door: str = "DOCK-1"
) -> None:
    dock.create_door(conn, code=door, kind="both")
    if conn.execute("SELECT 1 FROM dock_carriers WHERE code = 'FASTHAUL'").fetchone() is None:
        dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    appointment = dock.book_appointment(
        conn,
        door_code=door,
        carrier_code="FASTHAUL",
        kind="ship",
        window_start=f"{day}T08:00:00Z",
        window_end=f"{day}T10:00:00Z",
        detention_rate_cents_per_minute=85,
    )
    dock.check_in(conn, str(appointment["number"]), arrived_at=f"{day}T08:05:00Z")
    dock.complete(conn, str(appointment["number"]), departed_at=f"{day}T10:35:00Z")
    assign_detention_customer(
        conn, appointment_number=str(appointment["number"]), customer_code="ACME"
    )
    job = tempering.schedule_job(
        conn,
        kind="blast_freeze",
        chamber_code="BLAST-1",
        lines=[(lot_id, 40)],
        target_core_milli=-18_000,
        planned_minutes=240,
        scheduled_start_at=f"{day}T06:00:00Z",
        rate_cents_per_unit_hour=12,
    )
    tempering.start_job(conn, str(job["number"]), at=f"{day}T06:00:00Z")
    tempering.complete_job(
        conn, str(job["number"]), achieved_core_milli=-19_000, at=f"{day}T09:00:00Z"
    )


def test_billed_day_detention_and_tempering_carry_forward(conn: sqlite3.Connection) -> None:
    lot_id = seed_warehouse(conn)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 10, '2026-11-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()

    def invoice(start: str, end: str) -> dict[str, Any]:
        return billing_invoices.generate_invoice(
            conn, customer_code="ACME", period_start=start, period_end=end
        )

    november = invoice("2026-11-01", "2026-11-30")
    assert november["total_cents"] == 3500
    billing_invoices.issue_invoice(conn, str(november["number"]), issued_at="2026-12-01")

    # Late paperwork typed into the billed November period.
    seed_detention_and_tempering(conn, lot_id)

    december = invoice("2026-12-01", "2026-12-31")
    assert december["total_cents"] == 7515
    amounts = {str(line["kind"]): int(line["amount_cents"]) for line in december["lines"]}
    assert amounts["detention"] == 2975
    assert amounts["tempering"] == 1440

    # Claimed once: January prices neither charge again.
    january = billing.preview_charges(
        conn, customer_code="ACME", period_start="2027-01-01", period_end="2027-01-31"
    )
    assert january["detention_cents"] == 0
    assert january["tempering_cents"] == 0


def test_carry_only_from_a_billed_period_not_an_unbilled_one(
    conn: sqlite3.Connection,
) -> None:
    # Hand money, tax-free: each detention fee is 35 min x 85 = 2975
    # and each tempering fee is 40 x 12 x 3 = 1440. October is never
    # invoiced (a void October invoice does not count), so the
    # October fees belong to October alone: November prices storage
    # only (10 x 30 x 10 + 10 x 50 = 3500), and December prices its
    # storage (10 x 31 x 10 = 3100) plus the late-typed November
    # fees carried forward once (2975 + 1440), total 7515. Billing
    # October itself afterwards prices its two fees, 4415, so every
    # fee lands on exactly one invoice.
    lot_id = seed_warehouse(conn)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 10, '2026-11-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    seed_detention_and_tempering(conn, lot_id, day="2026-10-15")
    customer_id = int(conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()["id"])
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, period_start, "
        "period_end, subtotal_cents, tax_cents, total_cents, paid_cents, "
        "created_at) VALUES (?, 'INV-2026-9000', 'void', '2026-10-01', "
        "'2026-10-31', 0, 0, 0, 0, '2026-11-01T00:00:00Z')",
        (customer_id,),
    )
    conn.commit()

    def invoice(start: str, end: str) -> dict[str, Any]:
        return billing_invoices.generate_invoice(
            conn, customer_code="ACME", period_start=start, period_end=end
        )

    november = invoice("2026-11-01", "2026-11-30")
    assert november["total_cents"] == 3500
    assert [line["kind"] for line in november["lines"]] == ["storage", "receiving"]

    seed_detention_and_tempering(conn, lot_id, day="2026-11-15", door="DOCK-2")
    december = invoice("2026-12-01", "2026-12-31")
    assert december["total_cents"] == 7515
    amounts = {str(line["kind"]): int(line["amount_cents"]) for line in december["lines"]}
    assert amounts["detention"] == 2975
    assert amounts["tempering"] == 1440

    january = billing.preview_charges(
        conn, customer_code="ACME", period_start="2027-01-01", period_end="2027-01-31"
    )
    assert january["detention_cents"] == 0
    assert january["tempering_cents"] == 0

    october = invoice("2026-10-01", "2026-10-31")
    assert october["total_cents"] == 4415
    amounts = {str(line["kind"]): int(line["amount_cents"]) for line in october["lines"]}
    assert amounts == {"detention": 2975, "tempering": 1440}


def seed_invoice(conn: sqlite3.Connection, number: str, *, status: str = "issued") -> None:
    existing = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    customer_id = int(existing["id"]) if existing else seed_customer(conn, "ACME")
    conn.execute(
        "INSERT INTO invoices (customer_id, number, status, issued_at, due_at, "
        "period_start, period_end, subtotal_cents, tax_cents, total_cents, "
        "paid_cents, created_at) VALUES (?, ?, ?, '2026-12-01T00:00:00Z', "
        "'2026-12-31', '2026-11-01', '2026-11-30', 10000, 0, 10000, 0, "
        "'2026-12-01T00:00:00Z')",
        (customer_id, number, status),
    )
    conn.commit()


def test_future_payment_credit_and_issue_are_refused(conn: sqlite3.Connection) -> None:
    seed_invoice(conn, "INV-2026-9001")
    with pytest.raises(ValidationError, match="in the future"):
        billing_invoices.record_payment(
            conn, "INV-2026-9001", amount_cents=10000, received_at=FUTURE
        )
    row = conn.execute(
        "SELECT status, paid_cents FROM invoices WHERE number = 'INV-2026-9001'"
    ).fetchone()
    assert (row["status"], row["paid_cents"]) == ("issued", 0)

    with pytest.raises(ValidationError, match="in the future"):
        billing_extras.issue_credit_note(
            conn, "INV-2026-9001", reason="late", amount_cents=4000, issued_at=FUTURE
        )
    note = billing_extras.issue_credit_note(
        conn, "INV-2026-9001", reason="late", amount_cents=4000, issued_at="2026-12-02"
    )
    seed_invoice(conn, "INV-2026-9002")
    with pytest.raises(ValidationError, match="in the future"):
        apply_credit(
            conn, str(note["number"]), "INV-2026-9002", amount_cents=3000, applied_at=FUTURE
        )
    with pytest.raises(ValidationError, match="in the future"):
        refund_credit(conn, str(note["number"]), amount_cents=1000, refunded_at=FUTURE)
    row = conn.execute("SELECT paid_cents FROM invoices WHERE number = 'INV-2026-9002'").fetchone()
    assert row["paid_cents"] == 0

    seed_invoice(conn, "INV-2026-9003", status="draft")
    with pytest.raises(ValidationError, match="in the future"):
        billing_invoices.issue_invoice(conn, "INV-2026-9003", issued_at=FUTURE)


def test_snapshot_import_future_event_times_are_refused(conn: sqlite3.Connection) -> None:
    lot_id = seed_warehouse(conn)
    seed_detention_and_tempering(conn, lot_id)
    sites.create_site(conn, code="NORTH", name="North depot")
    assets.register_asset(
        conn,
        code="A-1",
        name="Compressor",
        category="refrigeration",
        acquired_on="2026-11-15",
        cost_cents=120000,
        salvage_cents=12000,
        useful_life_months=12,
        site_code="NORTH",
    )
    snapshot = interchange.export_snapshot(conn)

    def future_dock(document: dict[str, Any]) -> None:
        row = document["dock_appointments"][0]
        for field in ("window_start", "window_end", "arrived_at", "departed_at", "closed_at"):
            row[field] = (
                row[field].replace("2026-11-15", "2999-11-15").replace("2026-12-30", "2999-11-15")
            )

    def future_tempering(document: dict[str, Any]) -> None:
        row = document["tempering_jobs"][0]
        for field in ("scheduled_start_at", "scheduled_end_at", "started_at", "finished_at"):
            if row[field]:
                row[field] = row[field].replace("2026-11-15", "2999-11-15")

    def future_asset(document: dict[str, Any]) -> None:
        document["fixed_assets"][0]["acquired_on"] = "2999-11-15"

    for mutate in (future_dock, future_tempering, future_asset):
        document = copy.deepcopy(snapshot)
        mutate(document)
        fresh = db_module.connect(":memory:")
        try:
            summary = interchange.import_snapshot(fresh, document)
            assert summary["applied"] is False
            assert any("future" in str(error) for error in summary["errors"])
        finally:
            fresh.close()
