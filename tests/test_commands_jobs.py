"""CLI tests for the ``jobs`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.jobs_schema import apply_jobs_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_jobs_schema(conn)
    conn.close()
    return str(path)


def test_job_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "jobs",
        "create",
        "nightly backup",
        "--command",
        "backup --full",
        "--interval",
        "1440",
        "--at",
        "2026-12-26T00:00:00Z",
    )
    assert created["enabled"] is True
    assert created["next_run_at"] == "2026-12-27T00:00:00Z"

    # Not due yet, then due once the moment arrives.
    assert run_json(db_path, capsys, "jobs", "due", "--at", "2026-12-26T12:00:00Z") == []
    due = run_json(db_path, capsys, "jobs", "due", "--at", "2026-12-27T01:00:00Z")
    assert [entry["name"] for entry in due] == ["nightly backup"]
    assert due[0]["overdue_seconds"] == 3600

    run = run_json(
        db_path,
        capsys,
        "jobs",
        "mark-run",
        "nightly backup",
        "--started-at",
        "2026-12-27T01:00:00Z",
        "--duration",
        "312",
    )
    assert run["status"] == "success"
    assert run["next_run_at"] == "2026-12-28T00:00:00Z"

    shown = run_json(db_path, capsys, "jobs", "show", "NIGHTLY BACKUP")
    assert shown["total_runs"] == 1 and shown["last_status"] == "success"
    listed = run_json(db_path, capsys, "jobs", "list", "--enabled")
    assert [entry["name"] for entry in listed] == ["nightly backup"]
    runs = run_json(db_path, capsys, "jobs", "runs", "--name", "nightly backup")
    assert [entry["duration_seconds"] for entry in runs] == [312]

    updated = run_json(
        db_path,
        capsys,
        "jobs",
        "update",
        "nightly backup",
        "--interval",
        "720",
        "--at",
        "2026-12-27T06:00:00Z",
    )
    assert updated["changed"] == ["interval_minutes"]


def test_failure_disable_and_refusals_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(
        db_path,
        capsys,
        "jobs",
        "create",
        "expiry sweep",
        "--command",
        "sweep",
        "--interval",
        "60",
        "--start-at",
        "2026-12-26T01:00:00Z",
        "--at",
        "2026-12-26T00:00:00Z",
    )
    # A failed run still ledgers cleanly; the status is data.
    run = run_json(
        db_path,
        capsys,
        "jobs",
        "mark-run",
        "expiry sweep",
        "--failure",
        "--finished-at",
        "2026-12-26T01:02:00Z",
        "--note",
        "chamber offline",
    )
    assert run["status"] == "failure" and run["consecutive_failures"] == 1
    failures = run_json(db_path, capsys, "jobs", "runs", "--status", "failure")
    assert [entry["note"] for entry in failures] == ["chamber offline"]

    # Marking before the next moment is a typed refusal, not a crash.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "jobs",
        "mark-run",
        "expiry sweep",
        "--finished-at",
        "2026-12-26T01:30:00Z",
    )
    assert code != 0
    assert "not due until" in err
    # ...unless the operator names it a manual run.
    manual = run_json(
        db_path,
        capsys,
        "jobs",
        "mark-run",
        "expiry sweep",
        "--finished-at",
        "2026-12-26T01:30:00Z",
        "--manual",
    )
    assert manual["manual"] is True

    disabled = run_json(
        db_path, capsys, "jobs", "disable", "expiry sweep", "--at", "2026-12-26T02:00:00Z"
    )
    assert disabled["enabled"] is False
    assert run_json(db_path, capsys, "jobs", "due", "--at", "2026-12-27T00:00:00Z") == []
    enabled = run_json(
        db_path, capsys, "jobs", "enable", "expiry sweep", "--at", "2026-12-27T00:00:00Z"
    )
    assert enabled["next_run_at"] == "2026-12-27T01:00:00Z"

    # A duplicate name is a typed conflict; human output lists jobs.
    code, _out, err = run_captured(
        db_path, capsys, "jobs", "create", "EXPIRY SWEEP", "--command", "sweep", "--interval", "60"
    )
    assert code != 0
    assert "already exists" in err
    code, out, _err = run_captured(db_path, capsys, "jobs", "list")
    assert code == 0
    assert "expiry sweep" in out
