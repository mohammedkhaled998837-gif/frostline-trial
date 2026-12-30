"""CLI tests for the quality command group."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline.quality_schema import apply_quality_schema
from helpers import seed_chamber


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_quality_schema(conn)
    seed_chamber(conn, "FZ-01")
    conn.close()
    return str(path)


def test_quality_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path, "quality", "checklist", "create", "DAILY-PROBE", "Daily probe checks", "--json"
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "checklist",
            "add-item",
            "DAILY-PROBE",
            "--prompt",
            "Freezer air temperature",
            "--type",
            "numeric",
            "--min",
            "-25",
            "--max",
            "-18",
            "--unit",
            "C",
            "--severity",
            "critical",
            "--json",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "checklist",
            "add-item",
            "DAILY-PROBE",
            "--prompt",
            "Door seal intact",
            "--severity",
            "major",
        )
        == 0
    )
    assert "Door seal intact" in capsys.readouterr().out

    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "schedule",
            "DAILY-PROBE",
            "--chamber",
            "FZ-01",
            "--date",
            "2026-12-26",
            "--assigned",
            "sam",
            "--json",
        )
        == 0
    )
    inspection = json.loads(capsys.readouterr().out)
    inspection_id = inspection["id"]

    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "record",
            str(inspection_id),
            "--item",
            "1",
            "--measured",
            "-10.5",
            "--actor",
            "sam",
            "--json",
        )
        == 0
    )
    recorded = json.loads(capsys.readouterr().out)
    assert recorded["results"][0]["outcome"] == "fail"
    assert recorded["results"][0]["measured_milli"] == -10_500

    # Completing with item 2 unanswered is a clean typed error, not a crash.
    assert run(db_path, "quality", "inspection", "complete", str(inspection_id)) == 5
    capsys.readouterr()

    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "record",
            str(inspection_id),
            "--item",
            "2",
            "--outcome",
            "pass",
            "--actor",
            "sam",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "complete",
            str(inspection_id),
            "--actor",
            "sam",
            "--json",
        )
        == 0
    )
    completed = json.loads(capsys.readouterr().out)
    assert completed["result"] == "fail"
    assert len(completed["raised_ncr_ids"]) == 1
    ncr_id = completed["raised_ncr_ids"][0]

    assert run(db_path, "quality", "ncr", "list", "--status", "open", "--json") == 0
    ncrs = json.loads(capsys.readouterr().out)
    assert ncrs[0]["severity"] == "critical"

    assert (
        run(
            db_path,
            "quality",
            "action",
            "add",
            str(ncr_id),
            "--title",
            "Repair compressor",
            "--owner",
            "sam",
            "--due",
            "2026-12-30",
            "--json",
        )
        == 0
    )
    action = json.loads(capsys.readouterr().out)
    action_id = action["id"]
    assert (
        run(
            db_path,
            "quality",
            "action",
            "complete",
            str(action_id),
            "--note",
            "compressor swapped",
            "--actor",
            "sam",
        )
        == 0
    )
    capsys.readouterr()
    # Self-verification is refused with a validation exit code.
    assert (
        run(
            db_path,
            "quality",
            "action",
            "verify",
            str(action_id),
            "--note",
            "fine",
            "--actor",
            "sam",
        )
        == 2
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "action",
            "verify",
            str(action_id),
            "--note",
            "holds -20C",
            "--actor",
            "qa",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "ncr",
            "close",
            str(ncr_id),
            "--note",
            "verified",
            "--actor",
            "qa",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "closed"

    assert run(db_path, "quality", "summary", "--as-of", "2026-12-26", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["open_nonconformances"] == 0
    assert summary["checklist_pass_rates"][0]["pass_rate_percent"] == 0.0


def test_quality_cli_errors_and_recurring(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "quality", "checklist", "create", "WEEKLY", "Weekly audit") == 0
    capsys.readouterr()
    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "schedule",
            "WEEKLY",
            "--area",
            "Receiving dock",
            "--date",
            "2026-12-20",
            "--every-days",
            "7",
            "--occurrences",
            "2",
            "--json",
        )
        == 0
    )
    series = json.loads(capsys.readouterr().out)
    assert [entry["scheduled_for"] for entry in series] == ["2026-12-20", "2026-12-27"]

    assert (
        run(
            db_path,
            "quality",
            "inspection",
            "due",
            "--as-of",
            "2026-12-26",
            "--within-days",
            "0",
            "--json",
        )
        == 0
    )
    due = json.loads(capsys.readouterr().out)
    assert len(due) == 1
    assert due[0]["overdue"] is True

    # A malformed measured value is a validation error (exit 2).
    assert (
        run(
            db_path,
            "quality",
            "checklist",
            "add-item",
            "WEEKLY",
            "--prompt",
            "Probe",
            "--type",
            "numeric",
            "--min",
            "warm",
            "--severity",
            "minor",
        )
        == 2
    )
    capsys.readouterr()
    # Unknown checklist is not-found (exit 3).
    assert run(db_path, "quality", "checklist", "show", "NOPE") == 3
    capsys.readouterr()
