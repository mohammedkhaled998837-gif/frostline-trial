"""CLI tests for the ``location-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import locations
from frostline.locationhold_schema import apply_locationhold_schema
from helpers import seed_chamber


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_locationhold_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    conn.close()
    return str(path)


def test_location_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "location-holds", "check", "A-01-2")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "location-holds",
        "place",
        "A-01-2",
        "Rack upright bent",
        "--category",
        "structural",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["location_code"] == "A-01-2"
    assert created["category"] == "structural"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same location is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "location-holds",
        "place",
        "A-01-2",
        "Sprinkler leaking",
        "--category",
        "maintenance",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active access hold" in err

    listed = run_json(db_path, capsys, "location-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "location-holds", "show", str(created["id"]))
    assert shown["reason"] == "Rack upright bent"

    updated = run_json(
        db_path,
        capsys,
        "location-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "location-holds", "check", "A-01-2")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "location-holds",
        "release",
        str(created["id"]),
        "--note",
        "Upright replaced and inspected",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Upright replaced and inspected"

    code, _out, _err = run_captured(db_path, capsys, "location-holds", "check", "A-01-2")
    assert code == 0


def test_location_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown location, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "location-holds",
        "place",
        "Z-99-9",
        "Rack damage",
        "--category",
        "structural",
        "--severity",
        "critical",
    )
    assert code == 3
    assert "location" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "location-holds",
        "place",
        "A-01-2",
        "Rack damage",
        "--category",
        "structural",
        "--severity",
        "critical",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "location-holds", "show", "999")
    assert code == 3
    assert "location hold" in err
