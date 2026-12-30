"""CLI tests for the incidents command group."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.incidents_schema import apply_incidents_schema
from frostline.timeutil import today_utc

DUE = (today_utc() + timedelta(days=3)).isoformat()
TODAY = today_utc().isoformat()


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_incidents_schema(conn)
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_incident_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "incidents",
        "create",
        "temperature",
        "Freezer FZ-01 warmed to -9C",
        "--severity",
        "high",
        "--chamber",
        "FZ-01",
        "--reported-by",
        "sam",
        "--containment",
        "Stock moved to FZ-02",
    )
    number = created["number"]
    assert created["status"] == "open"

    run_json(db_path, capsys, "incidents", "investigate", number)
    run_json(
        db_path,
        capsys,
        "incidents",
        "root-cause",
        number,
        "--text",
        "Door seal torn",
    )
    action = run_json(
        db_path,
        capsys,
        "incidents",
        "action",
        "add",
        number,
        "corrective",
        "Replace door seal",
        "--owner",
        "maintenance",
        "--due",
        DUE,
    )
    run_json(
        db_path,
        capsys,
        "incidents",
        "action",
        "complete",
        str(action["id"]),
        "--note",
        "Seal replaced",
    )
    awaiting = run_json(db_path, capsys, "incidents", "verify", number)
    assert awaiting["status"] == "awaiting_verification"

    # Closure before a passed effectiveness check is refused.
    code, _out, err = run_captured(db_path, capsys, "incidents", "close", number)
    assert code != 0
    assert "effectiveness" in err

    run_json(
        db_path,
        capsys,
        "incidents",
        "effectiveness",
        number,
        "pass",
        "--by",
        "qa-lead",
        "--note",
        "Seven days in band",
    )
    closed = run_json(db_path, capsys, "incidents", "close", number)
    assert closed["status"] == "closed"

    shown = run_json(db_path, capsys, "incidents", "show", number)
    assert shown["actions"][0]["status"] == "completed"
    assert any(entry["kind"] == "effectiveness" for entry in shown["timeline"])

    listing = run_json(db_path, capsys, "incidents", "list", "--status", "closed")
    assert [row["number"] for row in listing] == [number]

    stats = run_json(
        db_path,
        capsys,
        "incidents",
        "report",
        "stats",
        "--from",
        TODAY,
        "--to",
        TODAY,
    )
    assert stats["total"] == 1
    assert stats["by_status"]["closed"] == 1

    overdue = run_json(db_path, capsys, "incidents", "report", "overdue")
    assert overdue["overdue_count"] == 0


def test_incident_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "incidents", "show", "INC-2026-9999")
    assert code != 0
    assert "INC-2026-9999" in err
    code, _out, err = run_captured(
        db_path,
        capsys,
        "incidents",
        "create",
        "temperature",
        "Warm chamber",
        "--chamber",
        "NOPE",
    )
    assert code != 0
    assert "NOPE" in err
