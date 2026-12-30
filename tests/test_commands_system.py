"""System CLI commands: health, metrics, log — plus CLI log wiring."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline.cli import main
from frostline.timeutil import now_ts


@pytest.fixture(autouse=True)
def no_log_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FROSTLINE_LOG_LEVEL", "FROSTLINE_LOG_FORMAT", "FROSTLINE_LOG_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "warehouse.db")


def seed_critical_excursion(db_path: str) -> None:
    conn = db_module.connect(db_path)
    ts = now_ts()
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO sensors (id, chamber_id, code, created_at) VALUES (1, 1, 'S1', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, "
        "direction, severity, status) VALUES (1, 1, ?, -5000, 'above', 'critical', 'open')",
        (ts,),
    )
    conn.commit()
    conn.close()


def test_health_ok_exit_zero(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "health"]) == 0
    out = capsys.readouterr().out
    assert "status: ok" in out
    assert "database" in out


def test_health_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "health", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["version"]
    assert any(check["name"] == "disk_space" for check in payload["checks"])


def test_health_degraded_exit_codes(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed_critical_excursion(db_path)
    assert main(["--db", db_path, "health"]) == 1
    assert "status: degraded" in capsys.readouterr().out
    # Container mode: degraded does not fail the check.
    assert main(["--db", db_path, "health", "--exit-on", "down"]) == 0
    capsys.readouterr()


def test_metrics_table_json_prometheus(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "metrics"]) == 0
    table = capsys.readouterr().out
    assert "frostline_stock_units_on_hand" in table
    assert "frostline_occupancy_percent" in table

    assert main(["--db", db_path, "metrics", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["metrics"]

    assert main(["--db", db_path, "metrics", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["metrics"]

    assert main(["--db", db_path, "metrics", "--format", "prometheus"]) == 0
    text = capsys.readouterr().out
    assert "# HELP frostline_stock_units_on_hand" in text
    assert "# TYPE frostline_orders gauge" in text
    assert 'frostline_orders{status="draft"} 0' in text


def test_log_config_reports_disabled(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "log", "config", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["enabled"] is False
    assert payload["level"] == "WARNING"

    assert main(["--db", db_path, "log", "config"]) == 0
    assert "Logging is off" in capsys.readouterr().out


def test_log_emit_writes_record(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "--db",
            db_path,
            "--log-format",
            "json",
            "log",
            "emit",
            "--level",
            "WARNING",
            "--message",
            "freezer door ajar",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.err.strip().splitlines()[-1])
    assert payload["level"] == "WARNING"
    assert payload["message"] == "freezer door ajar"
    assert payload["context"]["command"] == "log emit"


def test_cli_logging_opt_in_via_flags(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--db", db_path, "--log-level", "INFO", "--log-format", "json", "health"])
    assert code == 0
    captured = capsys.readouterr()
    assert "status: ok" in captured.out
    records = [json.loads(line) for line in captured.err.strip().splitlines()]
    finished = [r for r in records if r["message"] == "command finished"]
    assert finished and finished[0]["context"]["exit_code"] == 0
    assert finished[0]["context"]["command"] == "health"
    assert "duration_ms" in finished[0]["context"]


def test_cli_quiet_by_default(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "health"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""


def test_cli_error_is_logged_when_enabled(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "--db",
            db_path,
            "--log-level",
            "INFO",
            "--log-format",
            "json",
            "chamber",
            "show",
            "NOPE",
        ]
    )
    assert code == 3  # NotFoundError
    captured = capsys.readouterr()
    assert "error:" in captured.err
    records = [
        json.loads(line) for line in captured.err.strip().splitlines() if line.startswith("{")
    ]
    failures = [r for r in records if r["message"] == "command failed"]
    assert failures and failures[0]["context"]["error_type"] == "NotFoundError"


def test_bad_log_env_is_a_clean_error(
    db_path: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FROSTLINE_LOG_LEVEL", "chatty")
    assert main(["--db", db_path, "health"]) == 2
    assert "log level" in capsys.readouterr().err


def test_health_on_real_file_reports_disk(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db_path, "health", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    disk = next(c for c in payload["checks"] if c["name"] == "disk_space")
    assert disk["free_bytes"] > 0


def test_seeded_stock_shows_in_metrics(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    conn: sqlite3.Connection = db_module.connect(db_path)
    ts = now_ts()
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO locations (id, chamber_id, code, capacity_units, created_at) "
        "VALUES (1, 1, 'A-01-1', 100, ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO customers (id, code, name, created_at) VALUES (1, 'ACME', 'Acme', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO products (id, customer_id, sku, name, created_at) "
        "VALUES (1, 1, 'PEAS', 'Frozen peas', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO lots (id, product_id, lot_code, created_at) VALUES (1, 1, 'LOT-1', ?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (1, 1, 40, 10, ?)",
        (ts,),
    )
    conn.commit()
    conn.close()
    assert main(["--db", db_path, "metrics", "--format", "prometheus"]) == 0
    text = capsys.readouterr().out
    assert "frostline_stock_units_on_hand 40" in text
    assert "frostline_occupancy_percent 40" in text
