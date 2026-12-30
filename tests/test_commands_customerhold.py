"""CLI tests for the ``customer-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import catalog
from frostline import db as db_module
from frostline.customerhold_schema import apply_customerhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_customerhold_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    conn.close()
    return str(path)


def test_customer_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "customer-holds", "check", "ACME")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "ACME",
        "Export licence under review",
        "--category",
        "compliance",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["customer_code"] == "ACME"
    assert created["category"] == "compliance"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same customer is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "ACME",
        "Paperwork missing",
        "--category",
        "documentation",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active service hold" in err

    listed = run_json(db_path, capsys, "customer-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "customer-holds", "show", str(created["id"]))
    assert shown["reason"] == "Export licence under review"

    updated = run_json(
        db_path,
        capsys,
        "customer-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "customer-holds", "check", "ACME")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "customer-holds",
        "release",
        str(created["id"]),
        "--note",
        "Licence confirmed in date",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Licence confirmed in date"

    code, _out, _err = run_captured(db_path, capsys, "customer-holds", "check", "ACME")
    assert code == 0


def test_customer_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown customer, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "INITECH",
        "Licence review",
        "--category",
        "compliance",
        "--severity",
        "critical",
    )
    assert code == 3
    assert "customer" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "customer-holds",
        "place",
        "ACME",
        "Licence review",
        "--category",
        "compliance",
        "--severity",
        "critical",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "customer-holds", "show", "999")
    assert code == 3
    assert "customer hold" in err
