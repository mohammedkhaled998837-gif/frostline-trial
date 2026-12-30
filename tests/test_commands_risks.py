"""CLI tests for the risks command group."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.risks_schema import apply_risks_schema
from frostline.timeutil import today_utc

DUE = (today_utc() + timedelta(days=10)).isoformat()


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_risks_schema(conn)
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_risk_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "risks",
        "create",
        "temperature",
        "Compressor failure in FZ-01",
        "--likelihood",
        "3",
        "--impact",
        "5",
        "--owner",
        "maintenance",
        "--chamber",
        "FZ-01",
        "--identified-by",
        "sam",
    )
    number = created["number"]
    assert created["inherent_score"] == 15
    assert created["status"] == "identified"

    control = run_json(
        db_path,
        capsys,
        "risks",
        "control",
        "add",
        number,
        "Standby compressor auto-start",
        "--effectiveness",
        "partial",
    )
    assert control["status"] == "active"

    assessed = run_json(
        db_path,
        capsys,
        "risks",
        "assess",
        number,
        "--likelihood",
        "2",
        "--impact",
        "5",
        "--by",
        "qa-lead",
    )
    assert assessed["residual_score"] == 10
    assert assessed["status"] == "assessed"

    action = run_json(
        db_path,
        capsys,
        "risks",
        "action",
        "add",
        number,
        "Second standby unit",
        "--owner",
        "engineering",
        "--due",
        DUE,
        "--target-likelihood",
        "1",
        "--target-impact",
        "5",
    )
    treated = run_json(db_path, capsys, "risks", "treat", number)
    assert treated["status"] == "treating"
    run_json(
        db_path, capsys, "risks", "action", "complete", str(action["id"]), "--note", "Installed"
    )
    monitored = run_json(db_path, capsys, "risks", "monitor", number)
    assert monitored["status"] == "monitoring"

    shown = run_json(db_path, capsys, "risks", "show", number)
    assert len(shown["controls"]) == 1
    assert len(shown["actions"]) == 1
    assert len(shown["reviews"]) == 1

    listed = run_json(db_path, capsys, "risks", "list", "--band", "high")
    assert [row["number"] for row in listed] == [number]

    heat = run_json(db_path, capsys, "risks", "report", "heat-map")
    assert heat["total"] == 1
    assert heat["by_band"]["high"] == 1

    reviewed = run_json(
        db_path,
        capsys,
        "risks",
        "review",
        number,
        "--likelihood",
        "1",
        "--impact",
        "5",
        "--by",
        "qa-lead",
    )
    assert reviewed["residual_score"] == 5
    closed = run_json(db_path, capsys, "risks", "close", number, "--note", "Exposure low")
    assert closed["status"] == "closed"


def test_risk_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "risks",
        "create",
        "temperature",
        "Bad factors",
        "--likelihood",
        "9",
        "--impact",
        "5",
        "--owner",
        "maintenance",
    )
    assert code == 2
    assert "likelihood" in err
    code, _out, err = run_captured(db_path, capsys, "risks", "show", "RSK-2026-9999")
    assert code == 3
    assert "not found" in err


def test_risk_reports_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "risks",
        "create",
        "safety",
        "Forklift blind corner",
        "--likelihood",
        "4",
        "--impact",
        "4",
        "--owner",
        "safety",
        "--identified-on",
        (today_utc() - timedelta(days=120)).isoformat(),
    )
    overdue = run_json(db_path, capsys, "risks", "report", "overdue-reviews")
    assert overdue["overdue_count"] == 1
    assert overdue["risks"][0]["number"] == created["number"]
    top = run_json(db_path, capsys, "risks", "report", "top", "--limit", "5")
    assert top["risks"][0]["effective_score"] == 16
    code, out, _err = run_captured(db_path, capsys, "risks", "list")
    assert code == 0
    assert created["number"] in out
