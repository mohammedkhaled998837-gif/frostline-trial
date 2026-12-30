"""CLI tests for the maintenance command group."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cli_helpers import run, run_captured, run_json
from frostline import db as db_module
from frostline.maintenance_schema import apply_maintenance_schema
from helpers import seed_chamber

UTC = timezone.utc


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_maintenance_schema(conn)
    seed_chamber(conn, "FZ-01")
    chamber_id = conn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()["id"]
    conn.execute(
        "INSERT INTO sensors (chamber_id, code, name, installed_at, last_calibrated_at, "
        "calibration_due_at, status, created_at) VALUES (?, 'SENS-1', '', '', '', "
        "'2026-07-01T00:00:00Z', 'active', '2026-12-01T00:00:00Z')",
        (chamber_id,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_maintenance_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    equipment = run_json(
        db_path,
        capsys,
        "maintenance",
        "equipment",
        "add",
        "COMP-1",
        "Main compressor",
        "--kind",
        "compressor",
        "--chamber",
        "FZ-01",
        "--installed-on",
        "2026-01-15",
        "--warranty-until",
        "2999-01-15",
    )
    assert equipment["code"] == "COMP-1"  # type: ignore[index]
    assert equipment["chamber_code"] == "FZ-01"  # type: ignore[index]

    plan = run_json(
        db_path,
        capsys,
        "maintenance",
        "plan",
        "add",
        "COMP-Q",
        "COMP-1",
        "Quarterly service",
        "--interval-days",
        "90",
        "--first-due",
        "2026-12-01",
        "--checklist",
        "Oil, belts",
    )
    assert plan["next_due_on"] == "2026-12-01"  # type: ignore[index]

    due = run_json(
        db_path,
        capsys,
        "maintenance",
        "plan",
        "due",
        "--within-days",
        "30",
        "--as-of",
        "2026-12-26",
    )
    assert [row["code"] for row in due] == ["COMP-Q"]  # type: ignore[union-attr]
    assert due[0]["overdue"] is True  # type: ignore[index]

    order = run_json(
        db_path,
        capsys,
        "maintenance",
        "work",
        "create",
        "Quarterly service",
        "--plan",
        "COMP-Q",
        "--priority",
        "high",
        "--assignee",
        "sam",
    )
    number = order["number"]  # type: ignore[index]
    assert order["equipment_code"] == "COMP-1"  # type: ignore[index]

    started = run_json(db_path, capsys, "maintenance", "work", "start", number)
    assert started["status"] == "in_progress"  # type: ignore[index]

    downtime = run_json(
        db_path,
        capsys,
        "maintenance",
        "downtime",
        "log",
        "--reason",
        "Compressor trip",
        "--equipment",
        "COMP-1",
        "--work-order",
        number,
        "--started-at",
        "2026-12-25T03:00:00Z",
        "--ended-at",
        "2026-12-25T04:00:00Z",
    )
    assert downtime["minutes"] == 60  # type: ignore[index]
    assert downtime["chamber_code"] == "FZ-01"  # type: ignore[index]

    done = run_json(
        db_path,
        capsys,
        "maintenance",
        "work",
        "complete",
        number,
        "--cost-cents",
        "12500",
        "--downtime-minutes",
        "60",
        "--note",
        "Serviced",
        "--complete-plan",
    )
    assert done["status"] == "done"  # type: ignore[index]
    assert done["cost_cents"] == 12500  # type: ignore[index]

    plan_after = run_json(db_path, capsys, "maintenance", "plan", "show", "COMP-Q")
    today = datetime.now(UTC).date()
    assert plan_after["last_done_on"] == today.isoformat()  # type: ignore[index]
    assert plan_after["next_due_on"] == (today + timedelta(days=90)).isoformat()  # type: ignore[index]

    calibration_due = run_json(
        db_path,
        capsys,
        "maintenance",
        "calibration",
        "due",
        "--within-days",
        "30",
        "--as-of",
        "2026-12-26T00:00:00Z",
    )
    assert [row["code"] for row in calibration_due] == ["SENS-1"]  # type: ignore[union-attr]

    recorded = run_json(
        db_path,
        capsys,
        "maintenance",
        "calibration",
        "record",
        "SENS-1",
        "--calibrated-at",
        "2026-12-25T09:00:00Z",
        "--interval-days",
        "180",
        "--certificate",
        "CAL-88",
    )
    assert recorded["certificate_ref"] == "CAL-88"  # type: ignore[index]
    assert recorded["due_at"] == "2027-06-23T09:00:00Z"  # type: ignore[index]

    summary = run_json(db_path, capsys, "maintenance", "report", "summary", "--as-of", "2026-12-26")
    assert summary["open_work_total"] == 0  # type: ignore[index]
    assert summary["plans_overdue"] == 0  # type: ignore[index]
    assert summary["calibration_overdue"] == 0  # type: ignore[index]

    downtime_report = run_json(db_path, capsys, "maintenance", "report", "downtime")
    assert downtime_report[0]["chamber_code"] == "FZ-01"  # type: ignore[index]
    assert downtime_report[0]["closed_minutes"] == 60  # type: ignore[index]

    cost_report = run_json(db_path, capsys, "maintenance", "report", "cost")
    assert cost_report[0]["equipment_code"] == "COMP-1"  # type: ignore[index]
    assert cost_report[0]["cost_cents"] == 12500  # type: ignore[index]


def test_maintenance_calibration_cli_requires_due_or_interval(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = run_captured(
        db_path,
        capsys,
        "maintenance",
        "calibration",
        "record",
        "SENS-1",
        "--calibrated-at",
        "2026-12-25T09:00:00Z",
        "--certificate",
        "CAL-1",
    )
    assert code != 0
    assert "no default calibration interval" in err


def test_maintenance_human_output_and_lists(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        run(
            db_path,
            "maintenance",
            "equipment",
            "add",
            "DOOR-1",
            "Dock door",
            "--kind",
            "door",
            "--chamber",
            "FZ-01",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "DOOR-1" in out
    assert run(db_path, "maintenance", "equipment", "list") == 0
    assert "DOOR-1" in capsys.readouterr().out
    assert run(db_path, "maintenance", "equipment", "status", "DOOR-1", "maintenance") == 0
    capsys.readouterr()
    assert run(db_path, "maintenance", "work", "create", "Fix seal", "--equipment", "DOOR-1") == 0
    capsys.readouterr()
    assert run(db_path, "maintenance", "work", "list", "--open") == 0
    assert "Fix seal" in capsys.readouterr().out
    assert (
        run(
            db_path,
            "maintenance",
            "downtime",
            "log",
            "--reason",
            "Door stuck",
            "--chamber",
            "FZ-01",
            "--started-at",
            "2026-12-25T01:00:00Z",
        )
        == 0
    )
    capsys.readouterr()
    assert run(db_path, "maintenance", "downtime", "list", "--open") == 0
    assert "Door stuck" in capsys.readouterr().out
    assert (
        run(db_path, "maintenance", "downtime", "end", "1", "--ended-at", "2026-12-25T02:00:00Z")
        == 0
    )
    capsys.readouterr()


def test_maintenance_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown equipment: NotFoundError exit code 3.
    assert run(db_path, "maintenance", "equipment", "show", "GHOST") == 3
    capsys.readouterr()
    assert (
        run(
            db_path,
            "maintenance",
            "equipment",
            "add",
            "COMP-1",
            "Compressor",
            "--kind",
            "compressor",
            "--chamber",
            "FZ-01",
        )
        == 0
    )
    capsys.readouterr()
    # Duplicate code: ConflictError exit code 4.
    assert (
        run(db_path, "maintenance", "equipment", "add", "COMP-1", "Again", "--kind", "compressor")
        == 4
    )
    capsys.readouterr()
    # Retiring with an active plan: StateError exit code 5.
    assert (
        run(
            db_path,
            "maintenance",
            "plan",
            "add",
            "P-1",
            "COMP-1",
            "Service",
            "--interval-days",
            "30",
        )
        == 0
    )
    capsys.readouterr()
    assert run(db_path, "maintenance", "equipment", "status", "COMP-1", "retired") == 5
    capsys.readouterr()
    # Downtime with no target: ValidationError exit code 2.
    assert run(db_path, "maintenance", "downtime", "log", "--reason", "Nowhere") == 2
    capsys.readouterr()
    # Unknown work order: exit code 3.
    assert run(db_path, "maintenance", "work", "show", "WO-1999-9999") == 3
    capsys.readouterr()


def test_maintenance_missing_schema_is_typed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "plain.db"
    conn = db_module.connect(path)
    # Migration 5 creates the tables; drop them to simulate an older DB.
    for table in (
        "maintenance_downtime",
        "maintenance_calibrations",
        "maintenance_work_orders",
        "maintenance_plans",
        "maintenance_equipment",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    conn.close()
    # DatabaseError exit code 8, not a raw sqlite traceback.
    assert run(str(path), "maintenance", "equipment", "list") == 8
    assert "maintenance tables are missing" in capsys.readouterr().err
