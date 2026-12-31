"""Service tests for billing completed tempering jobs.

The standard job: 40 units at 12 cents per unit-hour, run for three
started hours, so the charge is exactly 40 * 12 * 3 = 1440 cents.
The standard card taxes at 1000 bps (10%), so a job-only invoice
totals 1440 + 144 = 1584 cents.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import billing, billing_extras_runs, billing_invoices, tempering, tempering_billing
from frostline.billing_invoice_store import persist_draft_invoice
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
)
from frostline.tempering_billing_schema import (
    apply_tempering_billing_schema,
    require_tempering_billing_schema,
)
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
JOB_CHARGE = 1440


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
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
    spare_lot_id = seed_lot(conn, peas_id, "LOT-1B")
    seed_stock_row(conn, lot_id=spare_lot_id, location_id=location_id, qty=100)
    beta_id = seed_customer(conn, "BETA")
    corn_id = seed_product(conn, beta_id, "CORN")
    beta_lot_id = seed_lot(conn, corn_id, "LOT-2")
    seed_stock_row(conn, lot_id=beta_lot_id, location_id=location_id, qty=80)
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
    yield {
        "lot_id": lot_id,
        "spare_lot_id": spare_lot_id,
        "beta_lot_id": beta_lot_id,
        "acme_id": acme_id,
    }


def schedule(
    conn: sqlite3.Connection,
    lot_id: int,
    *,
    units: int = 40,
    rate: int = 12,
    start: str = "2026-12-20T06:00:00Z",
) -> str:
    job = tempering.schedule_job(
        conn,
        kind="blast_freeze",
        chamber_code="BLAST-1",
        lines=[(lot_id, units)],
        target_core_milli=-18_000,
        planned_minutes=240,
        scheduled_start_at=start,
        rate_cents_per_unit_hour=rate,
    )
    return str(job["number"])


def complete(
    conn: sqlite3.Connection,
    number: str,
    *,
    start: str = "2026-12-20T06:00:00Z",
    finish: str = "2026-12-20T09:00:00Z",
) -> dict[str, object]:
    tempering.start_job(conn, number, at=start)
    return tempering.complete_job(conn, number, achieved_core_milli=-19_000, at=finish)


def completed_job(conn: sqlite3.Connection, lot_id: int, **kwargs: object) -> str:
    number = schedule(conn, lot_id, **kwargs)  # type: ignore[arg-type]
    complete(conn, number)
    return number


def test_missing_link_table_is_typed_and_billing_still_works(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    conn.execute("DROP TABLE tempering_job_billing")
    conn.commit()
    with pytest.raises(DatabaseError):
        require_tempering_billing_schema(conn)
    with pytest.raises(DatabaseError):
        tempering_billing.unbilled_tempering_jobs(conn)
    # Storage billing on a pre-migration database must not break:
    # the preview simply carries no tempering lines yet.
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["tempering_jobs"] == []
    assert preview["tempering_cents"] == 0
    apply_tempering_billing_schema(conn)
    apply_tempering_billing_schema(conn)  # idempotent
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert preview["tempering_cents"] == JOB_CHARGE


def test_preview_selects_only_billable_jobs(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = completed_job(conn, seeded["lot_id"])
    # Failed job: charge zero, never billed. Its lot is quarantined
    # by the failure, so it runs on the spare lot.
    failed = schedule(conn, seeded["spare_lot_id"], units=10)
    tempering.start_job(conn, failed, at="2026-12-20T06:00:00Z")
    tempering.fail_job(conn, failed, reason="compressor trip", at="2026-12-20T07:00:00Z")
    # Cancelled and still-scheduled jobs.
    cancelled = schedule(conn, seeded["lot_id"], units=5)
    tempering.cancel_job(conn, cancelled)
    schedule(conn, seeded["lot_id"], units=5)
    # Another customer's completed job.
    completed_job(conn, seeded["beta_lot_id"], units=10)

    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    tempering_lines = [line for line in preview["lines"] if line["kind"] == "tempering"]
    assert len(tempering_lines) == 1
    assert tempering_lines[0]["amount_cents"] == JOB_CHARGE
    assert number in tempering_lines[0]["description"]
    assert preview["tempering_cents"] == JOB_CHARGE
    assert preview["subtotal_cents"] == JOB_CHARGE
    assert preview["tax_cents"] == 144
    assert preview["total_cents"] == 1584

    # A preview claims nothing: the job is still unbilled afterwards.
    unbilled = tempering_billing.unbilled_tempering_jobs(conn, customer_code="ACME")
    assert [job["number"] for job in unbilled["jobs"]] == [number]

    # Outside the finish period the job does not price.
    november = billing.preview_charges(
        conn, customer_code="ACME", period_start="2026-11-01", period_end="2026-11-30"
    )
    assert november["tempering_jobs"] == []


def test_generate_invoice_claims_job_once(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    number = completed_job(conn, seeded["lot_id"])
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    assert invoice["total_cents"] == 1584
    kinds = [line["kind"] for line in invoice["lines"]]
    assert kinds == ["tempering"]

    billed = tempering_billing.billed_tempering_jobs(conn)
    assert len(billed) == 1
    assert billed[0]["job_number"] == number
    assert billed[0]["invoice_number"] == invoice["number"]
    assert billed[0]["charge_cents"] == JOB_CHARGE
    assert billed[0]["active"] is True
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0

    # Same period again: December already has its invoice, so
    # generation refuses instead of doubling and names that invoice.
    with pytest.raises(ConflictError, match=f"{invoice['number']} already covers"):
        billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    # A later period does not re-price the December job.
    january = billing.preview_charges(
        conn, customer_code="ACME", period_start="2027-01-01", period_end="2027-01-31"
    )
    assert january["tempering_jobs"] == []
    # Even a forced overlapping regeneration cannot claim it twice:
    # the preview no longer selects a billed job.
    forced = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    assert forced["tempering_jobs"] == []


def test_billing_run_includes_tempering_and_dry_run_claims_nothing(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    dry = billing_extras_runs.billing_run(conn, dry_run=True, **DECEMBER)
    acme = next(o for o in dry["outcomes"] if o["customer_code"] == "ACME")
    assert acme["outcome"] == "would_generate"
    assert acme["total_cents"] == 1584
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 1

    run = billing_extras_runs.billing_run(conn, **DECEMBER)
    acme = next(o for o in run["outcomes"] if o["customer_code"] == "ACME")
    assert acme["outcome"] == "generated"
    assert acme["total_cents"] == 1584
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0

    rerun = billing_extras_runs.billing_run(conn, **DECEMBER)
    acme = next(o for o in rerun["outcomes"] if o["customer_code"] == "ACME")
    assert acme["outcome"] in ("skipped_overlap", "skipped_no_activity")
    assert len(tempering_billing.billed_tempering_jobs(conn)) == 1


def test_void_releases_job_for_rebilling(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    number = completed_job(conn, seeded["lot_id"])
    first = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    billing_invoices.void_invoice(conn, str(first["number"]))

    # The voided claim no longer holds the job.
    unbilled = tempering_billing.unbilled_tempering_jobs(conn, customer_code="ACME")
    assert [job["number"] for job in unbilled["jobs"]] == [number]

    second = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    assert second["number"] != first["number"]
    assert second["total_cents"] == 1584

    history = tempering_billing.billed_tempering_jobs(conn, include_released=True)
    assert len(history) == 2
    active = [row for row in history if row["active"]]
    released = [row for row in history if not row["active"]]
    assert active[0]["invoice_number"] == second["number"]
    assert released[0]["invoice_number"] == first["number"]
    assert "voided" in released[0]["release_reason"]


def test_explicit_release_requires_void_invoice(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    invoice = billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    with pytest.raises(StateError, match="voided"):
        tempering_billing.release_tempering_jobs(conn, invoice_number=str(invoice["number"]))
    with pytest.raises(NotFoundError):
        tempering_billing.release_tempering_jobs(conn, invoice_number="INV-2026-9999")

    billing_invoices.void_invoice(conn, str(invoice["number"]))
    result = tempering_billing.release_tempering_jobs(
        conn, invoice_number=str(invoice["number"]), reason="wrong period"
    )
    assert result["released_count"] == 1
    assert result["total_cents"] == JOB_CHARGE
    # Releasing again is a harmless no-op, not an error.
    again = tempering_billing.release_tempering_jobs(conn, invoice_number=str(invoice["number"]))
    assert again["released_count"] == 0
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 1


def test_prorated_invoice_includes_and_claims_tempering(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    invoice = billing_extras_runs.generate_invoice_prorated(conn, customer_code="ACME", **DECEMBER)
    assert invoice["total_cents"] == 1584
    assert [line["kind"] for line in invoice["lines"]] == ["tempering"]
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_minimum_charge_floors_whole_invoice(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    billing.create_rate_card(
        conn,
        name="Minimum 2026",
        customer_code="ACME",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=2000,
        tax_rate_bps=1000,
    )
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    # Tempering counts toward the floor: top-up is 2000 - 1440.
    minimum = [line for line in preview["lines"] if line["kind"] == "minimum"]
    assert len(minimum) == 1
    assert minimum[0]["amount_cents"] == 560
    assert preview["subtotal_cents"] == 2000
    assert preview["total_cents"] == 2200


def test_stale_preview_claim_rolls_back_invoice(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    completed_job(conn, seeded["lot_id"])
    preview = billing.preview_charges(conn, customer_code="ACME", **DECEMBER)
    # A concurrent invoice claims the job after our preview priced it.
    billing_invoices.generate_invoice(conn, customer_code="ACME", **DECEMBER)
    before = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    customer = billing.get_customer(conn, "ACME")
    with pytest.raises(ConflictError, match="already billed"):
        persist_draft_invoice(
            conn,
            customer=customer,
            preview=preview,
            settings=[],
            audit_action="invoice.generate",
            audit_detail={},
            actor=None,
        )
    after = conn.execute("SELECT COUNT(*) AS n FROM invoices").fetchone()["n"]
    assert after == before


def test_zero_charge_job_is_counted_not_billed(
    conn: sqlite3.Connection, seeded: dict[str, int]
) -> None:
    number = schedule(conn, seeded["lot_id"], units=10, rate=0)
    complete(conn, number)
    preview = tempering_billing.preview_tempering_billing(conn, customer_code="ACME", **DECEMBER)
    assert preview["job_count"] == 0
    assert preview["zero_charge_jobs"] == 1
    assert preview["total_cents"] == 0
    assert tempering_billing.unbilled_tempering_jobs(conn)["job_count"] == 0


def test_unbilled_aging_buckets(conn: sqlite3.Connection, seeded: dict[str, int]) -> None:
    completed_job(conn, seeded["lot_id"])  # finished 2026-12-20
    report = tempering_billing.unbilled_tempering_jobs(conn, as_of="2026-12-26")
    assert report["job_count"] == 1
    assert report["total_cents"] == JOB_CHARGE
    assert report["buckets"] == {"0-7": 1, "8-30": 0, "31-90": 0, "90+": 0}
    assert report["jobs"][0]["age_days"] == 6

    later = tempering_billing.unbilled_tempering_jobs(conn, as_of="2027-04-01")
    assert later["buckets"]["90+"] == 1
    assert later["bucket_cents"]["90+"] == JOB_CHARGE
