"""CLI tests for the training command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.training_schema import apply_training_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_training_schema(conn)
    conn.execute(
        "INSERT INTO labour_workers (code, name, role, hourly_rate_cents, status, "
        "note, created_at) VALUES "
        "('W-101', 'Omar Adel', 'driver', 1500, 'active', '', '2026-01-01T00:00:00Z'), "
        "('W-102', 'Sara Nabil', 'driver', 1500, 'active', '', '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_training_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    course = run_json(
        db_path,
        capsys,
        "training",
        "course",
        "add",
        "FLT-01",
        "Forklift refresher",
        "--category",
        "equipment",
        "--validity-months",
        "36",
        "--duration-minutes",
        "240",
        "--role",
        "driver",
    )
    assert course["required_roles"] == ["driver"]
    session = run_json(
        db_path,
        capsys,
        "training",
        "session",
        "schedule",
        "FLT-01",
        "--on",
        "2026-02-10",
        "--trainer",
        "A. Rahman",
        "--capacity",
        "2",
    )
    number = session["number"]
    run_json(db_path, capsys, "training", "session", "enrol", number, "W-101")
    run_json(db_path, capsys, "training", "session", "enrol", number, "W-102")
    run_json(
        db_path,
        capsys,
        "training",
        "session",
        "mark",
        number,
        "W-101",
        "--attended",
        "--assessment",
        "pass",
        "--score",
        "88",
    )
    run_json(db_path, capsys, "training", "session", "mark", number, "W-102", "--absent")
    done = run_json(db_path, capsys, "training", "session", "complete", number)
    assert done["competent_workers"] == ["W-101"]
    records = run_json(
        db_path, capsys, "training", "competency", "list", "W-101", "--as-of", "2026-02-11"
    )
    assert records[0]["course_code"] == "FLT-01"
    assert records[0]["expires_on"] == "2029-02-10"
    matrix = run_json(db_path, capsys, "training", "report", "compliance", "--as-of", "2026-02-11")
    assert matrix["counts"] == {"current": 1, "expiring_soon": 0, "expired": 0, "missing": 1}
    hours = run_json(
        db_path,
        capsys,
        "training",
        "report",
        "hours",
        "--from",
        "2026-02-01",
        "--to",
        "2026-02-28",
    )
    assert hours["total_minutes"] == 240


def test_manual_competency_and_expiry_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(
        db_path,
        capsys,
        "training",
        "course",
        "add",
        "FS-01",
        "Food safety basics",
        "--category",
        "food_safety",
        "--validity-months",
        "12",
        "--no-assessment",
        "--role",
        "driver",
    )
    record = run_json(
        db_path,
        capsys,
        "training",
        "competency",
        "record",
        "W-102",
        "FS-01",
        "--achieved",
        "2025-03-01",
        "--certificate",
        "EXT-9",
    )
    assert record["expires_on"] == "2026-03-01"
    alerts = run_json(
        db_path,
        capsys,
        "training",
        "report",
        "expiry",
        "--within-days",
        "60",
        "--as-of",
        "2026-02-01",
    )
    assert alerts["expiring_count"] == 1
    assert alerts["alerts"][0]["worker_code"] == "W-102"


def test_training_errors_are_typed_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = run_captured(db_path, capsys, "training", "course", "show", "NOPE-1")
    assert code != 0
    assert "NOPE-1" in err
    code, _out, _err = run_captured(
        db_path, capsys, "training", "session", "enrol", "TRN-2026-9999", "W-101"
    )
    assert code != 0
