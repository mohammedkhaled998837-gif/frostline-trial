"""CLI tests for the ``credit-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import catalog
from frostline import db as db_module
from frostline.credithold_schema import apply_credithold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_credithold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    conn.close()
    return str(path)


def test_credit_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "credit-holds", "check", "ACME")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "credit-holds",
        "place",
        "ACME",
        "Invoices 60 days overdue",
        "--note",
        "Chased twice",
        "--exposure",
        "12500.00",
    )
    assert created["customer_code"] == "ACME"
    assert created["status"] == "active"
    assert created["exposure_cents"] == 1_250_000

    # A second active hold for the same customer is refused.
    code, _out, err = run_captured(
        db_path, capsys, "credit-holds", "place", "ACME", "Bounced payment"
    )
    assert code == 4
    assert "already has active credit hold" in err

    listed = run_json(db_path, capsys, "credit-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "credit-holds", "show", str(created["id"]))
    assert shown["reason"] == "Invoices 60 days overdue"

    updated = run_json(
        db_path, capsys, "credit-holds", "update", str(created["id"]), "--exposure", "9000"
    )
    assert updated["changed"] == ["exposure_cents"]
    assert updated["exposure_cents"] == 900_000

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "credit-holds", "check", "ACME")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "credit-holds",
        "release",
        str(created["id"]),
        "--note",
        "Paid in full",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Paid in full"

    code, _out, _err = run_captured(db_path, capsys, "credit-holds", "check", "ACME")
    assert code == 0


def test_credit_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown customer, bad money, and a missing hold are typed refusals.
    code, _out, err = run_captured(db_path, capsys, "credit-holds", "place", "GAMMA", "Overdue")
    assert code == 3
    assert "customer" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "credit-holds",
        "place",
        "ACME",
        "Overdue",
        "--exposure",
        "lots",
    )
    assert code == 2
    assert "exposure" in err
    code, _out, err = run_captured(db_path, capsys, "credit-holds", "show", "999")
    assert code == 3
    assert "credit hold" in err
