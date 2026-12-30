"""CLI tests for the assets command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.assets_schema import apply_assets_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_assets_schema(conn)
    conn.execute(
        "INSERT INTO sites (code, name, timezone, city, country, status, created_at) "
        "VALUES ('NORTH', 'North depot', 'UTC', '', '', 'active', '2024-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_asset_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "assets",
        "add",
        "COMP-01",
        "Blast freezer compressor",
        "refrigeration",
        "--acquired",
        "2024-01-15",
        "--cost-cents",
        "120000",
        "--salvage-cents",
        "12000",
        "--life-months",
        "12",
        "--site",
        "NORTH",
        "--equipment",
        "COMP-01",
    )
    assert created["code"] == "COMP-01"
    assert created["status"] == "active"

    schedule = run_json(db_path, capsys, "assets", "schedule", "COMP-01")
    assert schedule["total_charge_cents"] == 108000
    assert schedule["rows"][0]["period"] == "2024-01"

    revalued = run_json(
        db_path,
        capsys,
        "assets",
        "revalue",
        "COMP-01",
        "--on",
        "2024-07-01",
        "--new-book-cents",
        "96000",
        "--reason",
        "Insurance valuation",
    )
    assert revalued["revaluations"][0]["delta_cents"] == 30000

    book = run_json(db_path, capsys, "assets", "report", "book", "--as-of", "2024-12-31")
    assert book["totals"]["book_value_cents"] == 12000

    journal = run_json(
        db_path,
        capsys,
        "assets",
        "report",
        "journal",
        "--from",
        "2024-01",
        "--to",
        "2024-12",
    )
    assert journal["total_depreciation_cents"] == 54000 + 84000
    assert journal["total_revaluation_delta_cents"] == 30000

    disposed = run_json(
        db_path,
        capsys,
        "assets",
        "dispose",
        "COMP-01",
        "--on",
        "2025-02-01",
        "--kind",
        "sale",
        "--proceeds-cents",
        "20000",
    )
    assert disposed["gain_loss_cents"] == 8000

    listing = run_json(db_path, capsys, "assets", "list", "--status", "disposed")
    assert [row["code"] for row in listing] == ["COMP-01"]


def test_asset_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "assets", "show", "NOPE-01")
    assert code != 0
    assert "NOPE-01" in err
    run_json(
        db_path,
        capsys,
        "assets",
        "add",
        "VAN-01",
        "Delivery van",
        "vehicles",
        "--acquired",
        "2024-03-01",
        "--cost-cents",
        "60000",
        "--life-months",
        "60",
        "--method",
        "declining_balance",
    )
    shown = run_json(db_path, capsys, "assets", "show", "VAN-01", "--as-of", "2024-03-31")
    # Double-declining over 60 months: 4000 bp annual, first charge 2000.
    assert shown["declining_rate_bp"] == 4000
    assert shown["accumulated_cents"] == 2000
    code, _out, _err = run_captured(
        db_path, capsys, "assets", "transfer", "VAN-01", "--site", "NOWHERE"
    )
    assert code != 0
