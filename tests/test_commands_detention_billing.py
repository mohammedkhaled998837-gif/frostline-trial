"""CLI tests for the dock detention billing leaves.

Seeds one detained appointment (35 minutes past the window at
85 cents/minute = 2975 cents, no reference, so unassigned) and a
10%-tax rate card, then drives bill-assign / bill-preview /
unbilled / billed / release through the real CLI, with the billing
run itself coming from the billing command group.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import billing, dock
from frostline import db as db_module
from frostline.detention_billing_schema import apply_detention_billing_schema
from helpers import seed_customer


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_detention_billing_schema(conn)
    seed_customer(conn, "ACME")
    dock.create_door(conn, code="DOCK-1", kind="both")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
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
    appointment = dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="ship",
        window_start="2026-12-20T08:00:00Z",
        window_end="2026-12-20T10:00:00Z",
        detention_rate_cents_per_minute=85,
    )
    number = str(appointment["number"])
    dock.check_in(conn, number, arrived_at="2026-12-20T08:05:00Z")
    dock.complete(conn, number, departed_at="2026-12-20T10:35:00Z")
    conn.close()
    return str(path)


def test_unassigned_then_assign_and_preview(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    unbilled = run_json(db_path, capsys, "dock", "unbilled", "--as-of", "2026-12-26")
    assert isinstance(unbilled, dict)
    assert unbilled["appointment_count"] == 0
    assert unbilled["unassigned_count"] == 1
    assert unbilled["unassigned_cents"] == 2975
    number = unbilled["unassigned"][0]["number"]

    assigned = run_json(db_path, capsys, "dock", "bill-assign", number, "ACME")
    assert isinstance(assigned, dict)
    assert assigned["customer_code"] == "ACME"
    assert assigned["detention_cents"] == 2975

    preview = run_json(
        db_path,
        capsys,
        "dock",
        "bill-preview",
        "ACME",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-31",
    )
    assert isinstance(preview, dict)
    assert preview["appointment_count"] == 1
    assert preview["total_cents"] == 2975
    assert preview["unassigned_count"] == 0

    # Human output renders too.
    assert run(db_path, "dock", "unbilled") == 0
    assert "APT-" in capsys.readouterr().out


def test_billing_run_bills_then_billed_and_release(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    unbilled = run_json(db_path, capsys, "dock", "unbilled")
    assert isinstance(unbilled, dict)
    number = unbilled["unassigned"][0]["number"]
    assert run(db_path, "dock", "bill-assign", number, "ACME") == 0
    capsys.readouterr()

    run_result = run_json(
        db_path, capsys, "billing", "run", "--start", "2026-12-01", "--end", "2026-12-31"
    )
    assert isinstance(run_result, dict)
    acme = next(o for o in run_result["outcomes"] if o["customer_code"] == "ACME")
    assert acme["outcome"] == "generated"
    assert acme["total_cents"] == 3273
    invoice_number = acme["invoice_number"]

    billed = run_json(db_path, capsys, "dock", "billed", "--invoice", invoice_number)
    assert isinstance(billed, list)
    assert len(billed) == 1
    assert billed[0]["charge_cents"] == 2975
    assert billed[0]["detention_minutes"] == 35
    assert billed[0]["active"] is True

    after = run_json(db_path, capsys, "dock", "unbilled")
    assert isinstance(after, dict)
    assert after["appointment_count"] == 0
    assert after["unassigned_count"] == 0

    # Release is refused while the invoice is live...
    assert run(db_path, "dock", "release", invoice_number) != 0
    capsys.readouterr()
    # ...and works once it is voided.
    assert run(db_path, "invoice", "void", invoice_number) == 0
    capsys.readouterr()
    released = run_json(db_path, capsys, "dock", "release", invoice_number)
    assert isinstance(released, dict)
    assert released["released_count"] == 1
    assert released["total_cents"] == 2975
