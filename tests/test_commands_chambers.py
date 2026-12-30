"""CLI tests for the chamber, sensor, reading, and excursion groups."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run, run_captured


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def seed_chamber_and_sensor(db_path: str) -> None:
    assert (
        run(
            db_path,
            "chamber",
            "add",
            "FZ-01",
            "--name",
            "Freezer 1",
            "--kind",
            "freezer",
            "--min-temp",
            "-25",
            "--max-temp",
            "-18",
            "--target-temp",
            "-21",
            "--severity-minor-limit",
            "2",
            "--severity-major-limit",
            "5",
            "--severity-sustained-minutes",
            "240",
        )
        == 0
    )
    assert run(db_path, "sensor", "add", "FZ-01-S1", "--chamber", "FZ-01") == 0


def test_chamber_add_show_list_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert run(db_path, "chamber", "show", "fz-01", "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["code"] == "FZ-01"
    assert shown["temp_max"] == "-18.0C"
    assert run(db_path, "--json", "chamber", "list") == 0
    listed = json.loads(capsys.readouterr().out)
    assert [row["code"] for row in listed] == ["FZ-01"]


def test_chamber_list_human_table(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert run(db_path, "chamber", "list") == 0
    out = capsys.readouterr().out
    assert "FZ-01" in out
    assert "Freezer 1" in out
    assert "-21.0C" in out


def test_chamber_update_and_summary(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert run(db_path, "chamber", "update", "FZ-01", "--status", "maintenance", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "maintenance"
    assert run(db_path, "chamber", "summary", "FZ-01", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["sensor_count"] == 1
    assert summary["in_range"] is None
    assert run(db_path, "chamber", "summary", "FZ-01") == 0
    out = capsys.readouterr().out
    assert "FZ-01-S1" in out


def test_sensor_commands(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert run(db_path, "sensor", "list", "--chamber", "FZ-01", "--json") == 0
    sensors = json.loads(capsys.readouterr().out)
    assert [s["code"] for s in sensors] == ["FZ-01-S1"]
    assert (
        run(
            db_path,
            "sensor",
            "calibrate",
            "FZ-01-S1",
            "--at",
            "2026-12-01T00:00:00Z",
            "--interval-days",
            "90",
            "--json",
        )
        == 0
    )
    calibrated = json.loads(capsys.readouterr().out)
    assert calibrated["calibration_due_at"] == "2027-03-01T00:00:00Z"
    assert run(db_path, "sensor", "status", "FZ-01-S1", "faulty", "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "faulty"
    assert run(db_path, "sensor", "show", "FZ-01-S1", "--json") == 0
    assert json.loads(capsys.readouterr().out)["chamber_code"] == "FZ-01"


def test_sensor_calibrate_cli_requires_due_or_interval(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    code, _out, err = run_captured(
        db_path, capsys, "sensor", "calibrate", "FZ-01-S1", "--at", "2026-12-01T00:00:00Z"
    )
    assert code != 0
    assert "no default calibration interval" in err
    with pytest.raises(SystemExit) as help_exit:
        run_captured(db_path, capsys, "sensor", "calibrate", "--help")
    assert help_exit.value.code == 0
    out = capsys.readouterr().out
    assert "--due-at" in out
    assert "one is required" in out


def test_sensor_calibration_due_command(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "sensor",
            "calibration-due",
            "--within-days",
            "30",
            "--as-of",
            "2026-12-20T00:00:00Z",
            "--json",
        )
        == 0
    )
    due = json.loads(capsys.readouterr().out)
    assert [entry["code"] for entry in due] == ["FZ-01-S1"]
    assert due[0]["never_calibrated"] is True


def test_reading_and_excursion_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "reading",
            "add",
            "FZ-01-S1",
            "--temp",
            "-14.5",
            "--at",
            "2026-12-20T00:00:00Z",
            "--json",
        )
        == 0
    )
    reading = json.loads(capsys.readouterr().out)
    assert reading["excursion_action"] == "opened"
    assert reading["in_range"] is False
    excursion_id = reading["excursion_id"]

    assert run(db_path, "excursion", "list", "--status", "open", "--json") == 0
    excursions = json.loads(capsys.readouterr().out)
    assert [e["id"] for e in excursions] == [excursion_id]
    assert excursions[0]["severity"] == "major"

    assert (
        run(
            db_path,
            "reading",
            "add",
            "FZ-01-S1",
            "--temp",
            "-20",
            "--at",
            "2026-12-20T02:00:00Z",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["excursion_action"] == "closed"

    assert run(db_path, "excursion", "ack", str(excursion_id), "--actor", "lee", "--json") == 0
    assert json.loads(capsys.readouterr().out)["acknowledged_by"] == "lee"
    assert (
        run(
            db_path,
            "excursion",
            "resolve",
            str(excursion_id),
            "--note",
            "door left ajar",
            "--json",
        )
        == 0
    )
    resolved = json.loads(capsys.readouterr().out)
    assert resolved["status"] == "resolved"
    assert resolved["duration_minutes"] == 120

    assert run(db_path, "excursion", "show", str(excursion_id), "--json") == 0
    assert json.loads(capsys.readouterr().out)["peak_temp"] == "-14.5C"
    assert run(db_path, "excursion", "report", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"] == 1
    assert report["by_status"]["resolved"] == 1


def test_reading_list_and_history(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_chamber_and_sensor(db_path)
    run(db_path, "reading", "add", "FZ-01-S1", "--temp", "-20", "--at", "2026-12-20T00:00:00Z")
    run(db_path, "reading", "add", "FZ-01-S1", "--temp", "-14", "--at", "2026-12-20T01:00:00Z")
    capsys.readouterr()
    assert run(db_path, "reading", "list", "--out-of-range", "--json") == 0
    breaches = json.loads(capsys.readouterr().out)
    assert [r["temp"] for r in breaches] == ["-14.0C"]
    assert run(db_path, "reading", "history", "--chamber", "FZ-01", "--json") == 0
    history = json.loads(capsys.readouterr().out)
    assert history["reading_count"] == 2
    assert history["out_of_range_count"] == 1
    assert run(db_path, "reading", "list") == 0
    assert "FZ-01-S1" in capsys.readouterr().out


def test_cli_errors_have_exit_codes_and_messages(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_chamber_and_sensor(db_path)
    capsys.readouterr()
    duplicate = run(
        db_path,
        "chamber",
        "add",
        "FZ-01",
        "--name",
        "Again",
        "--kind",
        "freezer",
        "--min-temp",
        "-25",
        "--max-temp",
        "-18",
        "--target-temp",
        "-21",
        "--severity-minor-limit",
        "2",
        "--severity-major-limit",
        "5",
        "--severity-sustained-minutes",
        "240",
    )
    assert duplicate == 4
    assert "already exists" in capsys.readouterr().err
    assert run(db_path, "chamber", "show", "NOPE") == 3
    assert "not found" in capsys.readouterr().err
    bad_band = run(
        db_path,
        "chamber",
        "add",
        "FZ-02",
        "--name",
        "Bad",
        "--kind",
        "freezer",
        "--min-temp",
        "-10",
        "--max-temp",
        "-18",
        "--target-temp",
        "-15",
        "--severity-minor-limit",
        "2",
        "--severity-major-limit",
        "5",
        "--severity-sustained-minutes",
        "240",
    )
    assert bad_band == 2
    assert "error:" in capsys.readouterr().err
