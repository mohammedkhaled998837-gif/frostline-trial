"""CLI tests for the ``quarantine`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import locations
from frostline.quarantine_schema import apply_quarantine_schema
from helpers import seed_chamber


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_quarantine_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    conn.close()
    return str(path)


def test_quarantine_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not quarantined yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "quarantine", "check", "A-01-2")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "quarantine",
        "place",
        "A-01-2",
        "Pest droppings found",
        "--kind",
        "pest",
        "--review-by",
        "2027-01-15",
    )
    assert created["location_code"] == "A-01-2"
    assert created["zone_kind"] == "pest"
    assert created["status"] == "active"

    # A second active hold for the same location is refused.
    code, _out, err = run_captured(db_path, capsys, "quarantine", "place", "A-01-2", "Racking bent")
    assert code == 4
    assert "already has active quarantine hold" in err

    listed = run_json(db_path, capsys, "quarantine", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "quarantine", "show", str(created["id"]))
    assert shown["reason"] == "Pest droppings found"

    updated = run_json(
        db_path, capsys, "quarantine", "update", str(created["id"]), "--review-by", "2027-01-20"
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "quarantine", "check", "A-01-2")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "quarantine",
        "release",
        str(created["id"]),
        "--note",
        "Deep cleaned and cleared",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Deep cleaned and cleared"

    code, _out, _err = run_captured(db_path, capsys, "quarantine", "check", "A-01-2")
    assert code == 0


def test_quarantine_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown location, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(db_path, capsys, "quarantine", "place", "Z-99-9", "Pest")
    assert code == 3
    assert "location" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "quarantine",
        "place",
        "A-01-2",
        "Pest",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "quarantine", "show", "999")
    assert code == 3
    assert "quarantine hold" in err
