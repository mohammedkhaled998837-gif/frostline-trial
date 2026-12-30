"""CLI tests for the ``vehicle-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline import yard
from frostline.vehiclehold_schema import apply_vehiclehold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_vehiclehold_schema(conn)
    yard.create_vehicle(conn, plate="TRL-204")
    conn.close()
    return str(path)


def test_vehicle_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "vehicle-holds", "check", "TRL-204")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "vehicle-holds",
        "place",
        "TRL-204",
        "Landing leg cracked",
        "--category",
        "damage",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["vehicle_plate"] == "TRL-204"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same vehicle is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "vehicle-holds",
        "place",
        "TRL-204",
        "Brake line leaking",
        "--category",
        "safety",
        "--severity",
        "critical",
    )
    assert code == 4
    assert "already has active roadworthiness hold" in err

    listed = run_json(db_path, capsys, "vehicle-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "vehicle-holds", "show", str(created["id"]))
    assert shown["reason"] == "Landing leg cracked"

    updated = run_json(
        db_path,
        capsys,
        "vehicle-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "vehicle-holds", "check", "TRL-204")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "vehicle-holds",
        "release",
        str(created["id"]),
        "--note",
        "Leg replaced and inspected",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Leg replaced and inspected"

    code, _out, _err = run_captured(db_path, capsys, "vehicle-holds", "check", "TRL-204")
    assert code == 0


def test_vehicle_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown vehicle, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "vehicle-holds",
        "place",
        "TRL-999",
        "Brake fault",
        "--category",
        "safety",
        "--severity",
        "major",
    )
    assert code == 3
    assert "vehicle" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "vehicle-holds",
        "place",
        "TRL-204",
        "Landing leg cracked",
        "--category",
        "damage",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "vehicle-holds", "show", "999")
    assert code == 3
    assert "vehicle hold" in err
