"""CLI tests for the mapping command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.mapping_schema import apply_mapping_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_mapping_schema(conn)
    conn.close()
    return str(path)


def seed(db_path: str, capsys: pytest.CaptureFixture[str]) -> str:
    run_json(
        db_path,
        capsys,
        "chamber",
        "add",
        "FZ-01",
        "--name",
        "Freezer one",
        "--kind",
        "freezer",
        "--min-temp",
        "-25",
        "--max-temp",
        "-15",
        "--target-temp",
        "-20",
        "--severity-minor-limit",
        "2",
        "--severity-major-limit",
        "5",
        "--severity-sustained-minutes",
        "240",
    )
    run_json(db_path, capsys, "sensor", "add", "FZ-01-A", "--chamber", "FZ-01")
    study = run_json(
        db_path,
        capsys,
        "mapping",
        "study",
        "create",
        "FZ-01",
        "--from",
        "2026-12-20T00:00:00Z",
        "--to",
        "2026-12-22T00:00:00Z",
        "--protocol",
        "loaded",
        "--tolerance",
        "2",
        "--min-readings",
        "2",
    )
    return str(study["number"])  # type: ignore[index]


def test_mapping_flow_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    number = seed(db_path, capsys)
    run_json(db_path, capsys, "mapping", "placement", "add", number, "P1", "--sensor", "FZ-01-A")
    run_json(db_path, capsys, "mapping", "placement", "add", number, "P2", "--logger", "LOG-01")
    run_json(db_path, capsys, "mapping", "study", "start", number)
    csv_path = tmp_path / "readings.csv"
    csv_path.write_text(
        "label,recorded_at,temp\n"
        "P1,2026-12-20T00:00:00Z,-20.0\n"
        "P1,2026-12-20T01:00:00Z,-20.4\n"
        "P2,2026-12-20T00:00:00Z,-19.0\n"
        "P2,2026-12-20T01:00:00Z,-18.6\n",
        encoding="utf-8",
    )
    imported = run_json(db_path, capsys, "mapping", "readings", "import", number, str(csv_path))
    assert imported["imported"] == 4  # type: ignore[index]
    analysis = run_json(db_path, capsys, "mapping", "analysis", number)
    assert analysis["verdict"] == "pass"  # type: ignore[index]
    assert analysis["hot_spot"] == "P2"  # type: ignore[index]
    completed = run_json(db_path, capsys, "mapping", "study", "complete", number)
    assert completed["verdict"] == "pass"  # type: ignore[index]
    uniformity = run_json(db_path, capsys, "mapping", "report", "uniformity")
    assert uniformity["passing"] == 1  # type: ignore[index]


def test_calibration_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db_path, capsys)
    plan = run_json(
        db_path,
        capsys,
        "mapping",
        "calibration",
        "plan",
        "FZ-01-A",
        "--interval-days",
        "180",
        "--tolerance",
        "0.5",
        "--provider",
        "CalLab",
    )
    assert plan["provider"] == "CalLab"  # type: ignore[index]
    cert = run_json(
        db_path,
        capsys,
        "mapping",
        "calibration",
        "record",
        "FZ-01-A",
        "--certificate",
        "CERT-1",
        "--as-found",
        "0.8",
        "--as-left",
        "0.1",
        "--at",
        "2026-12-01T00:00:00Z",
    )
    assert cert["result"] == "adjusted"  # type: ignore[index]
    overdue = run_json(
        db_path,
        capsys,
        "mapping",
        "report",
        "overdue",
        "--within-days",
        "365",
        "--as-of",
        "2026-12-20T00:00:00Z",
    )
    assert overdue["due_count"] == 1  # type: ignore[index]
    drift = run_json(db_path, capsys, "mapping", "report", "drift")
    assert drift["sensor_count"] == 1  # type: ignore[index]
    code, _out, err = run_captured(
        db_path,
        capsys,
        "mapping",
        "calibration",
        "record",
        "FZ-01-A",
        "--certificate",
        "CERT-1",
        "--as-found",
        "0",
        "--as-left",
        "0",
    )
    assert code != 0
    assert "already recorded" in err


def test_calibration_plan_cli_requires_stated_interval_and_tolerance(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db_path, capsys)
    with pytest.raises(SystemExit) as missing_both:
        run_captured(db_path, capsys, "mapping", "calibration", "plan", "FZ-01-A")
    assert missing_both.value.code == 2
    err = capsys.readouterr().err
    assert "--interval-days" in err
    assert "--tolerance" in err
    with pytest.raises(SystemExit):
        run_captured(
            db_path,
            capsys,
            "mapping",
            "calibration",
            "plan",
            "FZ-01-A",
            "--interval-days",
            "180",
        )
    assert "--tolerance" in capsys.readouterr().err


def test_mapping_bad_file(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    number = seed(db_path, capsys)
    code, _out, err = run_captured(
        db_path, capsys, "mapping", "readings", "import", number, "/nonexistent/readings.csv"
    )
    assert code != 0
    assert "cannot read readings file" in err
