"""Boundary and seeded-invariant tests for tempering billing.

Covers period membership by finish date, unbilled aging bucket
edges, minimum-charge interaction at exact equality, proration
across a mid-period rate change, repeated void/rebill cycles, and
claim rollback on tampered previews. A seeded run checks
charge-once conservation across many jobs.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import (
    billing,
    billing_extras_runs,
    billing_invoices,
    tempering,
    tempering_billing,
)
from frostline.billing_invoice_store import persist_draft_invoice
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.tempering_billing_schema import apply_tempering_billing_schema
from frostline.tempering_schema import apply_tempering_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_product,
    seed_stock_row,
)

DECEMBER = {"period_start": "2026-12-01", "period_end": "2026-12-31"}
JOB_CHARGE = 1440  # 40 units x 12 cents x 3 started hours


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> Iterator[dict[str, int]]:
    apply_tempering_schema(conn)
    apply_tempering_billing_schema(conn)
    seed_chamber(
        conn,
        "BLAST-1",
        kind="blast",
        temp_min_milli=-40_000,
        temp_max_milli=-30_000,
        target_milli=-35_000,
    )
    freezer_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, freezer_id, "FZ-01-A1")
    acme_id = seed_customer(conn, "ACME")
    peas_id = seed_product(conn, acme_id, "PEAS")
    lot_id = seed_lot(conn, peas_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=500)
    beta_id = seed_customer(conn, "BETA")
    corn_id = seed_product(conn, beta_id, "CORN")
    beta_lot_id = seed_lot(conn, corn_id, "LOT-2")
    seed_stock_row(conn, lot_id=beta_lot_id, location_id=location_id, qty=500)
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=1000,
    )
    yield {"lot_id": lot_id, "beta_lot_id": beta_lot_id}


def completed_job(
    conn: sqlite3.Connection,
    lot_id: int,
    *,
    units: int = 40,
    rate: int = 12,
    day: str = "2026-12-20",
    hours: int = 3,
) -> str:
    job = tempering.schedule_job(
        conn,
        kind="blast_freeze",
        chamber_code="BLAST-1",
        lines=[(lot_id, units)],
        target_core_milli=-18_000,
        planned_minutes=240,
        scheduled_start_at=f"{day}T06:00:00Z",
        rate_cents_per_unit_hour=rate,
    )
    number = str(job["number"])
    tempering.start_job(conn, number, at=f"{day}T06:00:00Z")
    tempering.complete_job(
        conn, number, achieved_core_milli=-19_000, at=f"{day}T{6 + hours:02d}:00:00Z"
    )
    return number


def acme_card(conn: sqlite3.Connection, **overrides: object) -> None:
    terms: dict[str, object] = {
        "name": "ACME terms",
        "customer_code": "ACME",
        "effective_from": "2026-01-01",
        "storage_cents_per_unit_day": 10,
        "receiving_cents_per_unit": 50,
        "picking_cents_per_unit": 30,
        "shipping_cents_per_order": 500,
        "min_charge_cents": 0,
        "tax_rate_bps": 1000,
    }
    terms.update(overrides)
    billing.create_rate_card(conn, **terms)  # type: ignore[arg-type]


def test_period_membership_by_finish_date(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    completed_job(conn, seeded["lot_id"], units=5, rate=10, hours=1, day="2026-10-31")
    first = completed_job(conn, seeded["lot_id"], units=5, rate=10, hours=1, day="2026-11-01")
    last = completed_job(conn, seeded["lot_id"], units=5, rate=10, hours=1, day="2026-11-30")
    completed_job(conn, seeded["lot_id"], units=5, rate=10, hours=1, day="2026-12-01")
    preview = tempering_billing.preview_tempering_billing(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    assert [job["number"] for job in preview["jobs"]] == [first, last]
    assert preview["total_cents"] == 100


def test_unbilled_aging_bucket_edges(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    # Ages against 2026-12-26: 7, 8, 30, 31, 90, and 91 days.
    for day in (
        "2026-12-19",
        "2026-12-18",
        "2026-11-26",
        "2026-11-25",
        "2026-09-27",
        "2026-09-26",
    ):
        completed_job(conn, seeded["lot_id"], units=5, rate=10, hours=1, day=day)
    report = tempering_billing.unbilled_tempering_jobs(conn, as_of="2026-12-26")
    assert report["buckets"] == {"0-7": 1, "8-30": 2, "31-90": 2, "90+": 1}
    assert report["bucket_cents"] == {"0-7": 50, "8-30": 100, "31-90": 100, "90+": 50}
    assert sorted(job["age_days"] for job in report["jobs"]) == [7, 8, 30, 31, 90, 91]
    # An as_of before a finish date ages that job zero, never negative.
    early = tempering_billing.unbilled_tempering_jobs(conn, as_of="2026-09-01")
    assert all(job["age_days"] == 0 for job in early["jobs"])
    assert early["buckets"]["0-7"] == 6


def test_minimum_exactly_met_adds_no_top_up(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    acme_card(conn, min_charge_cents=JOB_CHARGE)
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert [line["kind"] for line in preview["lines"]] == ["tempering"]
    assert preview["subtotal_cents"] == JOB_CHARGE


def test_minimum_one_cent_above_charge_tops_up_one_cent(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    acme_card(conn, min_charge_cents=JOB_CHARGE + 1)
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    minimum = [line for line in preview["lines"] if line["kind"] == "minimum"]
    assert len(minimum) == 1
    assert minimum[0]["amount_cents"] == 1
    assert preview["subtotal_cents"] == JOB_CHARGE + 1


def test_zero_charge_only_period_bills_nothing_and_no_minimum(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    acme_card(conn, min_charge_cents=2000)
    completed_job(conn, seeded["lot_id"], units=10, rate=0)
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["lines"] == []
    assert preview["subtotal_cents"] == 0
    assert preview["total_cents"] == 0
    with pytest.raises(ValidationError, match="nothing billable"):
        billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)


def test_zero_and_positive_jobs_together(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    completed_job(conn, seeded["lot_id"], units=10, rate=0)
    number = completed_job(conn, seeded["lot_id"])
    preview = tempering_billing.preview_tempering_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["job_count"] == 1
    assert preview["zero_charge_jobs"] == 1
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    assert invoice["total_cents"] == 1584
    billed = tempering_billing.billed_tempering_jobs(conn)
    assert [row["job_number"] for row in billed] == [number]
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_prorated_tempering_taxed_at_final_card(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    # Mid-period change: tax doubles from 2026-12-15. Jobs finished
    # either side of the change price whole, taxed at the final card.
    acme_card(conn, name="ACME December rise", effective_from="2026-12-15", tax_rate_bps=2000)
    completed_job(conn, seeded["lot_id"], day="2026-12-10")
    completed_job(conn, seeded["lot_id"], day="2026-12-20")
    preview = billing_extras_runs.preview_charges_prorated(conn, customer_code="ACME", **DECEMBER)
    assert preview["prorated"] is True
    assert preview["tempering_cents"] == 2 * JOB_CHARGE
    assert preview["subtotal_cents"] == 2 * JOB_CHARGE
    assert preview["tax_cents"] == 576  # 20% of 2880, the final card's rate
    invoice = billing_extras_runs.generate_invoice_prorated(conn, customer_code="ACME", **DECEMBER)
    assert invoice["total_cents"] == 2 * JOB_CHARGE + 576
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_prorated_minimum_floors_once_at_final_terms(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    acme_card(
        conn,
        name="ACME December minimum",
        effective_from="2026-12-15",
        min_charge_cents=2000,
    )
    completed_job(conn, seeded["lot_id"], day="2026-12-10")
    preview = billing_extras_runs.preview_charges_prorated(conn, customer_code="ACME", **DECEMBER)
    minimum = [line for line in preview["lines"] if line["kind"] == "minimum"]
    assert len(minimum) == 1
    assert minimum[0]["amount_cents"] == 560
    assert preview["subtotal_cents"] == 2000
    assert preview["total_cents"] == 2200


def test_repeated_void_rebill_cycles_charge_once(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = completed_job(conn, seeded["lot_id"])
    numbers = []
    for _ in range(3):
        invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
        assert invoice["total_cents"] == 1584
        numbers.append(str(invoice["number"]))
        if len(numbers) < 3:
            billing_invoices.void_invoice(conn, str(invoice["number"]))
            unbilled = tempering_billing.unbilled_tempering_jobs(conn, customer_code="ACME")
            assert [job["number"] for job in unbilled["jobs"]] == [number]
    history = tempering_billing.billed_tempering_jobs(conn, include_released=True)
    assert len(history) == 3
    active = [row for row in history if row["active"]]
    assert len(active) == 1
    assert active[0]["invoice_number"] == numbers[-1]
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_release_on_live_invoice_refused_whatever_the_customer(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = completed_job(conn, seeded["beta_lot_id"], units=10)
    invoice = billing_invoices.generate_invoice(conn, customer_code="BETA", **DECEMBER)
    with pytest.raises(StateError, match="voided"):
        tempering_billing.release_tempering_jobs(conn, invoice_number=str(invoice["number"]))
    # The refusal frees nothing: the job stays billed exactly once.
    billed = tempering_billing.billed_tempering_jobs(conn)
    assert [row["job_number"] for row in billed] == [number]
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_claim_with_duplicated_job_rolls_back(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    preview["tempering_jobs"] = preview["tempering_jobs"] * 2
    before = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    with pytest.raises(ConflictError, match="already billed"):
        persist_draft_invoice(
            conn,
            customer=billing.get_customer(conn, "ACME"),
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    after = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    assert after == before
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 1


def test_claim_with_tampered_charge_rolls_back(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    preview["tempering_jobs"][0]["charge_cents"] = JOB_CHARGE - 1
    before = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    with pytest.raises(ConflictError, match="changed while invoicing"):
        persist_draft_invoice(
            conn,
            customer=billing.get_customer(conn, "ACME"),
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    after = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    assert after == before
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 1


def test_billed_jobs_filters(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    completed_job(conn, seeded["lot_id"])
    completed_job(conn, seeded["beta_lot_id"], units=10)
    acme_invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    billing_invoices.generate_invoice(conn, customer_code="BETA", **DECEMBER)
    assert len(tempering_billing.billed_tempering_jobs(conn)) == 2
    by_customer = tempering_billing.billed_tempering_jobs(conn, customer_code="acme")
    assert len(by_customer) == 1
    assert by_customer[0]["customer_code"] == "ACME"
    by_invoice = tempering_billing.billed_tempering_jobs(
        conn, invoice_number=str(acme_invoice["number"]).lower()
    )
    assert len(by_invoice) == 1
    assert tempering_billing.billed_tempering_jobs(conn, invoice_number="INV-2026-9999") == []


def test_two_jobs_ordered_by_finish_and_summed(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    later = completed_job(conn, seeded["lot_id"], units=10, rate=10, hours=1, day="2026-12-22")
    earlier = completed_job(conn, seeded["lot_id"], units=20, rate=10, hours=2, day="2026-12-18")
    preview = tempering_billing.preview_tempering_billing(conn, customer_code="ACME", **DECEMBER)
    assert [job["number"] for job in preview["jobs"]] == [earlier, later]
    assert preview["total_cents"] == 400 + 100
    assert [line["amount_cents"] for line in preview["lines"]] == [400, 100]


def test_charge_once_conservation_seeded(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    rng = random.Random(4242)
    expected_total = 0
    for index in range(8):
        units = rng.randint(1, 40)
        rate = rng.randint(1, 30)
        hours = rng.randint(1, 5)
        completed_job(
            conn,
            seeded["lot_id"],
            units=units,
            rate=rate,
            hours=hours,
            day=f"2026-12-{3 + index:02d}",
        )
        expected_total += units * rate * hours
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["tempering_cents"] == expected_total
    assert preview["subtotal_cents"] == expected_total
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    assert invoice["subtotal_cents"] == expected_total
    assert tempering_billing.unbilled_tempering_jobs(conn)["total_cents"] == 0
    billing_invoices.void_invoice(conn, str(invoice["number"]))
    assert tempering_billing.unbilled_tempering_jobs(conn)["total_cents"] == expected_total
    rebilled = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    assert rebilled["subtotal_cents"] == expected_total
    active = [r for r in tempering_billing.billed_tempering_jobs(conn) if r["active"]]
    assert sum(r["charge_cents"] for r in active) == expected_total
