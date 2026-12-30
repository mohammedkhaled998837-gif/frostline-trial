"""CLI tests for the yard command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_captured, run_json
from frostline import db as db_module
from frostline.yard_schema import apply_yard_schema

DAY = "2026-12-20"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_yard_schema(conn)
    conn.close()
    return str(path)


def seed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "dock", "carrier", "add", "FASTHAUL", "Fast Haul Ltd")
    spot = run_json(db_path, capsys, "yard", "spot", "add", "PLUG-01", "--kind", "reefer_plug")
    assert spot["kind"] == "reefer_plug"  # type: ignore[index]
    run_json(db_path, capsys, "yard", "spot", "add", "YARD-01")
    vehicle = run_json(
        db_path,
        capsys,
        "yard",
        "vehicle",
        "add",
        "RFR-200",
        "--kind",
        "reefer_trailer",
        "--carrier",
        "FASTHAUL",
        "--setpoint",
        "-18.5",
    )
    assert vehicle["reefer_setpoint_milli"] == -18_500  # type: ignore[index]


def test_yard_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path, capsys)
    stay = run_json(
        db_path, capsys, "yard", "check-in", "RFR-200", "PLUG-01", "--at", f"{DAY}T08:00:00Z"
    )
    assert stay["plugged"] is True  # type: ignore[index]
    check = run_json(
        db_path, capsys, "yard", "temp-check", "RFR-200", "-15.0", "--at", f"{DAY}T09:00:00Z"
    )
    assert check["excursion"] is True  # type: ignore[index]
    assert check["deviation_milli"] == 3_500  # type: ignore[index]
    occupancy = run_json(db_path, capsys, "yard", "report", "occupancy")
    assert occupancy["plugs_occupied"] == 1  # type: ignore[index]
    moved = run_json(
        db_path, capsys, "yard", "move", "RFR-200", "YARD-01", "--at", f"{DAY}T10:00:00Z"
    )
    assert moved["plugged"] is False  # type: ignore[index]
    departed = run_json(db_path, capsys, "yard", "check-out", "RFR-200", "--at", f"{DAY}T12:00:00Z")
    assert departed["dwell_minutes"] == 240  # type: ignore[index]
    stays = run_json(db_path, capsys, "yard", "stays", "--status", "departed")
    assert len(stays) == 1  # type: ignore[arg-type]
    reefer = run_json(db_path, capsys, "yard", "report", "reefer")
    assert reefer["excursions"] == 1  # type: ignore[index]


def test_yard_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path, capsys)
    code, _out, err = run_captured(db_path, capsys, "yard", "check-in", "NOPE-1", "PLUG-01")
    assert code == 3
    assert "not found" in err
    code, _out, err = run_captured(
        db_path, capsys, "yard", "vehicle", "add", "RFR-201", "--kind", "reefer_trailer"
    )
    assert code == 2
    assert "setpoint" in err
    assert run(db_path, "yard", "spot", "list") == 0
    capsys.readouterr()
