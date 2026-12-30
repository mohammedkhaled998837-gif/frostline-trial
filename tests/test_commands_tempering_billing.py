"""CLI tests for the tempering billing leaves.

Seeds one completed job (40 units, 12 cents/unit-hour, three started
hours = 1440 cents) and a 10%-tax rate card, then drives
bill-preview / unbilled / billed / release through the real CLI,
with the billing run itself coming from the billing command group.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import billing, tempering
from frostline import db as db_module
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


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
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
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "PEAS")
    lot_id = seed_lot(conn, product_id, "LOT-1")
    seed_stock_row(conn, lot_id=lot_id, location_id=location_id, qty=100)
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
    job = tempering.schedule_job(
        conn,
        kind="blast_freeze",
        chamber_code="BLAST-1",
        lines=[(lot_id, 40)],
        target_core_milli=-18_000,
        planned_minutes=240,
        scheduled_start_at="2026-12-20T06:00:00Z",
        rate_cents_per_unit_hour=12,
    )
    tempering.start_job(conn, str(job["number"]), at="2026-12-20T06:00:00Z")
    tempering.complete_job(
        conn, str(job["number"]), achieved_core_milli=-19_000, at="2026-12-20T09:00:00Z"
    )
    conn.close()
    return str(path)


def test_bill_preview_and_unbilled(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    preview = run_json(
        db_path,
        capsys,
        "tempering",
        "bill-preview",
        "ACME",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-31",
    )
    assert isinstance(preview, dict)
    assert preview["job_count"] == 1
    assert preview["total_cents"] == 1440

    unbilled = run_json(db_path, capsys, "tempering", "unbilled", "--as-of", "2026-12-26")
    assert isinstance(unbilled, dict)
    assert unbilled["job_count"] == 1
    assert unbilled["buckets"]["0-7"] == 1

    # Human output renders too.
    assert run(db_path, "tempering", "unbilled") == 0
    assert "JOB-" in capsys.readouterr().out


def test_billing_run_bills_then_billed_and_release(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_result = run_json(
        db_path, capsys, "billing", "run", "--start", "2026-12-01", "--end", "2026-12-31"
    )
    assert isinstance(run_result, dict)
    acme = next(o for o in run_result["outcomes"] if o["customer_code"] == "ACME")
    assert acme["outcome"] == "generated"
    assert acme["total_cents"] == 1584
    invoice_number = acme["invoice_number"]

    billed = run_json(db_path, capsys, "tempering", "billed", "--invoice", invoice_number)
    assert isinstance(billed, list)
    assert len(billed) == 1
    assert billed[0]["charge_cents"] == 1440
    assert billed[0]["active"] is True

    unbilled = run_json(db_path, capsys, "tempering", "unbilled")
    assert isinstance(unbilled, dict)
    assert unbilled["job_count"] == 0

    # Release is refused while the invoice is live...
    assert run(db_path, "tempering", "release", invoice_number) != 0
    capsys.readouterr()
    # ...and works once it is voided.
    assert run(db_path, "invoice", "void", invoice_number) == 0
    capsys.readouterr()
    released = run_json(db_path, capsys, "tempering", "release", invoice_number)
    assert isinstance(released, dict)
    assert released["released_count"] == 1

    history = run_json(db_path, capsys, "tempering", "billed", "--include-released")
    assert isinstance(history, list)
    assert len(history) == 1
    assert history[0]["active"] is False
