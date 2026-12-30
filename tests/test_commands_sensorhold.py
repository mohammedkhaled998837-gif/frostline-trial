"""CLI tests for the ``sensor-holds`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from chambers_helpers import make_chamber, make_sensor
from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.sensorhold_schema import apply_sensorhold_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_sensorhold_schema(conn)
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    conn.close()
    return str(path)


def test_sensor_hold_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Not on hold yet: check exits 0.
    code, _out, _err = run_captured(db_path, capsys, "sensor-holds", "check", "FZ-01-S1")
    assert code == 0

    created = run_json(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S1",
        "Drifting 2 degrees high",
        "--category",
        "drift",
        "--severity",
        "critical",
        "--review-by",
        "2027-01-15",
    )
    assert created["sensor_code"] == "FZ-01-S1"
    assert created["category"] == "drift"
    assert created["severity"] == "critical"
    assert created["status"] == "active"

    # A second active hold for the same sensor is refused.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S1",
        "Probe cable frayed",
        "--category",
        "damage",
        "--severity",
        "major",
    )
    assert code == 4
    assert "already has active hold" in err

    listed = run_json(db_path, capsys, "sensor-holds", "list", "--status", "active")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "sensor-holds", "show", str(created["id"]))
    assert shown["reason"] == "Drifting 2 degrees high"

    updated = run_json(
        db_path,
        capsys,
        "sensor-holds",
        "update",
        str(created["id"]),
        "--review-by",
        "2027-01-20",
    )
    assert updated["changed"] == ["review_by"]
    assert updated["review_by"] == "2027-01-20"

    # check exits 1 while the hold is active.
    code, _out, _err = run_captured(db_path, capsys, "sensor-holds", "check", "FZ-01-S1")
    assert code == 1

    released = run_json(
        db_path,
        capsys,
        "sensor-holds",
        "release",
        str(created["id"]),
        "--note",
        "Recalibrated against reference",
    )
    assert released["status"] == "released"
    assert released["release_note"] == "Recalibrated against reference"

    code, _out, _err = run_captured(db_path, capsys, "sensor-holds", "check", "FZ-01-S1")
    assert code == 0


def test_sensor_hold_refusals_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown sensor, bad date, and a missing hold are typed refusals.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S99",
        "Drift",
        "--category",
        "drift",
        "--severity",
        "major",
    )
    assert code == 3
    assert "sensor" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "sensor-holds",
        "place",
        "FZ-01-S1",
        "Drift",
        "--category",
        "drift",
        "--severity",
        "major",
        "--review-by",
        "soon",
    )
    assert code == 2
    assert "review by" in err
    code, _out, err = run_captured(db_path, capsys, "sensor-holds", "show", "999")
    assert code == 3
    assert "sensor hold" in err
