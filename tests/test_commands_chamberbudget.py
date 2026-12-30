"""CLI tests for the ``chamber-budgets`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import chambers, energy
from frostline import db as db_module
from frostline.chamberbudget_schema import apply_chamberbudget_schema
from frostline.energy_schema import apply_energy_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_chamberbudget_schema(conn)
    apply_energy_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    energy.create_meter(conn, code="FZ1-METER", name="Freezer 1 meter", chamber_code="FZ-01")
    energy.record_reading(
        conn, "FZ1-METER", cumulative_milli_kwh=1_000_000, read_at="2026-11-01T00:00:00Z"
    )
    energy.record_reading(
        conn, "FZ1-METER", cumulative_milli_kwh=11_000_000, read_at="2026-11-30T00:00:00Z"
    )
    conn.close()
    return str(path)


def test_chamber_budgets_lifecycle_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    created = run_json(
        db_path,
        capsys,
        "chamber-budgets",
        "create",
        "FZ-01",
        "2026-11",
        "9000.5",
        "--alert-percent",
        "85",
    )
    assert created["budget_milli_kwh"] == 9_000_500
    assert created["budget_kwh"] == "9000.5"
    assert created["alert_percent"] == 85

    listed = run_json(db_path, capsys, "chamber-budgets", "list", "--month", "2026-11")
    assert [row["chamber_code"] for row in listed] == ["FZ-01"]
    shown = run_json(db_path, capsys, "chamber-budgets", "show", "FZ-01", "2026-11")
    assert shown["period_month"] == "2026-11"

    # 10000 kWh used against a 9000.5 ceiling: over, exit 1.
    code, out, _err = run_captured(
        db_path, capsys, "chamber-budgets", "variance", "2026-11", "--json"
    )
    assert code == 1
    assert '"status": "over"' in out

    updated = run_json(
        db_path, capsys, "chamber-budgets", "update", "FZ-01", "2026-11", "--kwh", "20000"
    )
    assert updated["changed"] == ["budget_milli_kwh"]
    code, out, _err = run_captured(
        db_path, capsys, "chamber-budgets", "variance", "2026-11", "--json"
    )
    assert code == 0
    assert '"status": "within"' in out

    deleted = run_json(db_path, capsys, "chamber-budgets", "delete", "FZ-01", "2026-11")
    assert deleted["deleted"] is True


def test_chamber_budgets_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "chamber-budgets", "create", "FZ-01", "2026-11", "9000")
    code, _out, err = run_captured(
        db_path, capsys, "chamber-budgets", "create", "FZ-01", "2026-11", "9000"
    )
    assert code != 0
    assert "already has" in err
    code, _out, err = run_captured(
        db_path, capsys, "chamber-budgets", "create", "FZ-01", "2026-13", "9000"
    )
    assert code != 0
    assert "period month" in err
    code, _out, _err = run_captured(
        db_path, capsys, "chamber-budgets", "create", "FZ-01", "2027-01", "1.2345"
    )
    assert code != 0
