"""CLI tests for the ``report-subscriptions`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.report_subscriptions_schema import apply_report_subscriptions_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_report_subscriptions_schema(conn)
    conn.close()
    return str(path)


def test_subscription_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "report-subscriptions",
        "create",
        "weekly compliance",
        "--report",
        "compliance",
        "--cadence",
        "weekly",
        "--weekday",
        "monday",
        "--format",
        "csv",
        "--recipient",
        "qa@example.com",
        "--recipient",
        "ops@example.com",
        "--at",
        "2026-12-26T05:00:00Z",
    )
    assert created["next_due_at"] == "2026-12-28T06:00:00Z"
    assert created["weekday"] == 0
    assert created["recipients"] == ["qa@example.com", "ops@example.com"]
    sub_id = str(created["id"])

    listed = run_json(db_path, capsys, "report-subscriptions", "list", "--cadence", "weekly")
    assert [entry["id"] for entry in listed] == [created["id"]]
    shown = run_json(db_path, capsys, "report-subscriptions", "show", sub_id)
    assert shown["name"] == "weekly compliance"

    assert (
        run_json(db_path, capsys, "report-subscriptions", "due", "--at", "2026-12-27T06:00:00Z")
        == []
    )
    due = run_json(db_path, capsys, "report-subscriptions", "due", "--at", "2026-12-28T06:00:00Z")
    assert due[0]["period_start"] == "2026-12-21"
    assert due[0]["period_end"] == "2026-12-27"

    run = run_json(
        db_path,
        capsys,
        "report-subscriptions",
        "mark-run",
        sub_id,
        "--at",
        "2026-12-28T06:05:00Z",
        "--note",
        "sent to qa",
    )
    assert run["period_end"] == "2026-12-27"
    assert run["next_due_at"] == "2027-01-04T06:00:00Z"
    runs = run_json(db_path, capsys, "report-subscriptions", "runs", "--subscription", sub_id)
    assert runs[0]["note"] == "sent to qa"

    paused = run_json(db_path, capsys, "report-subscriptions", "pause", sub_id)
    assert paused["status"] == "paused"
    resumed = run_json(
        db_path,
        capsys,
        "report-subscriptions",
        "resume",
        sub_id,
        "--at",
        "2027-01-02T05:00:00Z",
    )
    assert resumed["status"] == "active"
    assert resumed["next_due_at"] == "2027-01-04T06:00:00Z"


def test_cli_rejects_bad_schedule(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "report-subscriptions",
        "create",
        "broken",
        "--report",
        "occupancy",
        "--cadence",
        "weekly",
        "--recipient",
        "ops@example.com",
    )
    assert code != 0
    assert "weekday" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "report-subscriptions",
        "create",
        "broken",
        "--report",
        "occupancy",
        "--cadence",
        "weekly",
        "--weekday",
        "funday",
        "--recipient",
        "ops@example.com",
    )
    assert code != 0
    assert "weekday" in err
