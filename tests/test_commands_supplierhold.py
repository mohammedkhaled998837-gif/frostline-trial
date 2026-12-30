"""CLI tests for the ``supplier-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import purchasing
from frostline.supplierhold_schema import apply_supplierhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_supplierhold_schema(conn)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co")
    conn.close()
    return str(path)


def test_supplier_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "supplier-holds", "check", "GLOVE-CO")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "supplier-holds",
        "place",
        "GLOVE-CO",
        "Nitrile gloves split on arrival",
        "--category",
        "contamination",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["supplier_code"] == "GLOVE-CO"
    assert created["category"] == "contamination"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same supplier is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "supplier-holds",
        "place",
        "GLOVE-CO",
        "Certificates expired",
        "--category",
        "documentation",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active quality hold" in err

    listed = run_json(db_path, capsys, "supplier-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "supplier-holds", "show", str(created["id"]))
    assert shown["reason"] == "Nitrile gloves split on arrival"

    updated = run_json(
        db_path,
        capsys,
        "supplier-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "supplier-holds", "check", "GLOVE-CO")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "supplier-holds",
        "release",
        str(created["id"]),
        "--note",
        "Replacement batch passed inspection",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Replacement batch passed inspection"

    code, _out, _err = run_captured(db_path, capsys, "supplier-holds", "check", "GLOVE-CO")
    assert code == 0


def test_supplier_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown supplier, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "supplier-holds",
        "place",
        "NOPE-CO",
        "Gloves",
        "--category",
        "contamination",
        "--severity",
        "major",
    )
    assert code == 3
    assert "supplier" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "supplier-holds",
        "place",
        "GLOVE-CO",
        "Gloves",
        "--category",
        "contamination",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "supplier-holds", "show", "999")
    assert code == 3
    assert "supplier quality hold" in err
