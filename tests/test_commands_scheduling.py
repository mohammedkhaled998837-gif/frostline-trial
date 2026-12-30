"""CLI tests for the scheduling command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.labour_schema import apply_labour_schema
from frostline.scheduling_schema import apply_scheduling_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_labour_schema(conn)
    apply_scheduling_schema(conn)
    conn.close()
    return str(path)


def test_rota_leave_and_coverage_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "labour", "worker", "add", "W-01", "Sam Picker")
    pattern = run_json(
        db_path,
        capsys,
        "scheduling",
        "pattern",
        "create",
        "D2",
        "Two on, two off",
        "--day",
        "work:06:00:600:30:picker",
        "--day",
        "work:06:00:600:30:picker",
        "--day",
        "rest",
        "--day",
        "rest",
    )
    assert pattern["cycle_days"] == 4
    assert pattern["work_days_per_cycle"] == 2

    assignment = run_json(
        db_path,
        capsys,
        "scheduling",
        "assign",
        "create",
        "W-01",
        "D2",
        "--from",
        "2027-01-04",
    )
    generated = run_json(
        db_path,
        capsys,
        "scheduling",
        "roster",
        "generate",
        str(assignment["id"]),
        "--from",
        "2027-01-04",
        "--to",
        "2027-01-07",
    )
    assert generated["created_count"] == 2
    assert generated["rest_days"] == 2

    run_json(
        db_path,
        capsys,
        "scheduling",
        "leave",
        "policy",
        "W-01",
        "--minutes-per-month",
        "1000",
    )
    accrued = run_json(db_path, capsys, "scheduling", "leave", "accrue", "--period", "2027-01")
    assert accrued["credited"][0]["minutes"] == 1000
    leave = run_json(
        db_path,
        capsys,
        "scheduling",
        "leave",
        "request",
        "W-01",
        "--from",
        "2027-01-05",
        "--to",
        "2027-01-05",
        "--minutes",
        "570",
    )
    assert len(leave["conflicting_entry_ids"]) == 1
    approved = run_json(
        db_path, capsys, "scheduling", "leave", "approve", leave["number"], "--by", "sup"
    )
    assert approved["entries_marked_leave"] == 1
    balance = run_json(db_path, capsys, "scheduling", "leave", "balance", "W-01")
    assert balance["balance_minutes"] == 430

    run_json(
        db_path,
        capsys,
        "scheduling",
        "coverage",
        "set",
        "--weekday",
        "tuesday",
        "--start",
        "06:00",
        "--role",
        "picker",
        "--required",
        "1",
    )
    report = run_json(
        db_path,
        capsys,
        "scheduling",
        "coverage",
        "report",
        "--from",
        "2027-01-05",
        "--to",
        "2027-01-05",
    )
    # The only picker is on approved leave that Tuesday: a shortfall.
    assert report["rows"][0]["scheduled_headcount"] == 0
    assert report["total_shortfall"] == 1


def test_scheduling_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "scheduling",
        "pattern",
        "create",
        "BAD",
        "Bad days",
        "--day",
        "work:25:00:600",
    )
    assert code != 0
    assert "06:00" in err
    code, _out, err = run_captured(db_path, capsys, "scheduling", "pattern", "show", "NOPE")
    assert code != 0
    assert "not found" in err
