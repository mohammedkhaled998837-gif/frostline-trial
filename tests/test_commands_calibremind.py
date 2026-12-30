"""CLI tests for the ``calibration-reminders`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import chambers
from frostline import db as db_module
from frostline.calibremind_schema import apply_calibremind_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_calibremind_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="TEMP-01", last_calibrated_at="2026-01-01T00:00:00Z"
    )
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="TEMP-02", last_calibrated_at="2026-12-20T00:00:00Z"
    )
    conn.close()
    return str(path)


def test_calibration_reminders_lifecycle_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(
        db_path,
        capsys,
        "calibration-reminders",
        "create",
        "TEMPERATURE",
        "180",
        "--warn-before",
        "30",
    )
    assert created["sensor_type"] == "TEMPERATURE"
    assert created["interval_days"] == 180
    parked = run_json(
        db_path, capsys, "calibration-reminders", "create", "HUMIDITY", "90", "--disabled"
    )
    assert parked["enabled"] is False

    run_json(db_path, capsys, "calibration-reminders", "assign", "TEMP-01", "TEMPERATURE")
    run_json(db_path, capsys, "calibration-reminders", "assign", "TEMP-02", "TEMPERATURE")
    assignments = run_json(db_path, capsys, "calibration-reminders", "assignments")
    assert [entry["sensor_code"] for entry in assignments] == ["TEMP-01", "TEMP-02"]

    # TEMP-01 is overdue at the probe moment: due exits 1.
    code, out, _ = run_captured(
        db_path, capsys, "calibration-reminders", "due", "--at", "2026-12-28T00:00:00Z", "--json"
    )
    assert code == 1
    assert "TEMP-01" in out
    assert "TEMP-02" not in out

    updated = run_json(
        db_path, capsys, "calibration-reminders", "update", "TEMPERATURE", "--interval", "365"
    )
    assert updated["interval_days"] == 365
    shown = run_json(db_path, capsys, "calibration-reminders", "show", "TEMPERATURE")
    assert shown["warn_before_days"] == 30
    listed = run_json(db_path, capsys, "calibration-reminders", "list", "--enabled")
    assert [entry["sensor_type"] for entry in listed] == ["TEMPERATURE"]

    run_json(db_path, capsys, "calibration-reminders", "unassign", "TEMP-01")
    run_json(db_path, capsys, "calibration-reminders", "unassign", "TEMP-02")
    deleted = run_json(db_path, capsys, "calibration-reminders", "delete", "TEMPERATURE")
    assert deleted["deleted"] is True


def test_calibration_reminders_refusals_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run_captured(
        db_path, capsys, "calibration-reminders", "create", "TEMPERATURE", "0"
    )
    assert code == 2
    assert "interval" in err
    code, _, _ = run_captured(db_path, capsys, "calibration-reminders", "show", "PRESSURE")
    assert code == 3
    run_json(db_path, capsys, "calibration-reminders", "create", "TEMPERATURE", "180")
    code, _, _ = run_captured(
        db_path, capsys, "calibration-reminders", "create", "TEMPERATURE", "90"
    )
    assert code == 4
    code, _, _ = run_captured(
        db_path, capsys, "calibration-reminders", "assign", "GHOST-01", "TEMPERATURE"
    )
    assert code == 3
