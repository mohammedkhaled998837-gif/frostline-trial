"""CLI tests for the ``chamber-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import chambers
from frostline import db as db_module
from frostline.chamberhold_schema import apply_chamberhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_chamberhold_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Chamber FZ-01",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    conn.close()
    return str(path)


def test_chamber_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "chamber-holds", "check", "FZ-01")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "chamber-holds",
        "place",
        "FZ-01",
        "Refrigerant leak at evaporator",
        "--category",
        "safety",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["chamber_code"] == "FZ-01"
    assert created["category"] == "safety"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same chamber is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "chamber-holds",
        "place",
        "FZ-01",
        "Calibration overdue",
        "--category",
        "calibration",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active access hold" in err

    listed = run_json(db_path, capsys, "chamber-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "chamber-holds", "show", str(created["id"]))
    assert shown["reason"] == "Refrigerant leak at evaporator"

    updated = run_json(
        db_path,
        capsys,
        "chamber-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "chamber-holds", "check", "FZ-01")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "chamber-holds",
        "release",
        str(created["id"]),
        "--note",
        "Leak repaired and chamber aired",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Leak repaired and chamber aired"

    code, _out, _err = run_captured(db_path, capsys, "chamber-holds", "check", "FZ-01")
    assert code == 0


def test_chamber_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown chamber, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "chamber-holds",
        "place",
        "FZ-99",
        "Leak",
        "--category",
        "safety",
        "--severity",
        "critical",
    )
    assert code == 3
    assert "chamber" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "chamber-holds",
        "place",
        "FZ-01",
        "Leak",
        "--category",
        "safety",
        "--severity",
        "critical",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "chamber-holds", "show", "999")
    assert code == 3
    assert "chamber access hold" in err
