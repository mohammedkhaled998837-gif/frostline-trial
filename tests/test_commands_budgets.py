"""CLI tests for the budgets command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.budgets_schema import apply_budgets_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_budgets_schema(conn)
    conn.execute(
        "INSERT INTO sites (code, name, timezone, city, country, status, created_at) "
        "VALUES ('NORTH', 'North depot', 'UTC', '', '', 'active', '2024-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_budget_lifecycle_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    centre = run_json(
        db_path,
        capsys,
        "budgets",
        "centre",
        "add",
        "HALL-A",
        "Chamber hall A",
        "--kind",
        "warehouse",
        "--site",
        "NORTH",
    )
    assert centre["code"] == "HALL-A"
    assert centre["site_code"] == "NORTH"

    created = run_json(db_path, capsys, "budgets", "create", "2027")
    assert created["status"] == "draft"

    spread = run_json(
        db_path,
        capsys,
        "budgets",
        "line-annual",
        "2027",
        "HALL-A",
        "ENERGY",
        "--annual-cents",
        "1200000",
    )
    assert spread["monthly_cents"] == [100_000] * 12

    approved = run_json(db_path, capsys, "budgets", "approve", "2027")
    assert approved["status"] == "approved"
    assert approved["planned_cents"] == 1_200_000

    # Approved line changes need a reason.
    code, _out, err = run_captured(
        db_path,
        capsys,
        "budgets",
        "line-set",
        "2027",
        "HALL-A",
        "ENERGY",
        "--month",
        "1",
        "--amount-cents",
        "110000",
    )
    assert code != 0
    assert "revision reason" in err
    revised = run_json(
        db_path,
        capsys,
        "budgets",
        "line-set",
        "2027",
        "HALL-A",
        "ENERGY",
        "--month",
        "1",
        "--amount-cents",
        "110000",
        "--reason",
        "tariff rise",
    )
    assert revised["planned_cents"] == 1_210_000

    posted = run_json(
        db_path,
        capsys,
        "budgets",
        "actual",
        "2027",
        "HALL-A",
        "ENERGY",
        "--month",
        "1",
        "--amount-cents",
        "104250",
        "--reference",
        "INV-881",
    )
    assert posted["amount_cents"] == 104_250

    csv_path = tmp_path / "actuals.csv"
    csv_path.write_text(
        "centre,category,month,amount_cents,reference,note\n"
        "HALL-A,ENERGY,1,104250,INV-881,duplicate of the manual posting\n"
        "HALL-A,ENERGY,2,95000,INV-902,\n",
        encoding="utf-8",
    )
    imported = run_json(db_path, capsys, "budgets", "import", "2027", str(csv_path))
    assert imported["posted"] == 1
    assert imported["skipped_duplicates"] == 1

    variance = run_json(
        db_path, capsys, "budgets", "report", "variance", "2027", "--through-month", "2"
    )
    assert variance["totals"]["budget_ytd_cents"] == 210_000
    assert variance["totals"]["actual_ytd_cents"] == 199_250
    assert variance["totals"]["variance_cents"] == 10_750

    forecast = run_json(
        db_path, capsys, "budgets", "report", "forecast", "2027", "--through-month", "2"
    )
    assert forecast["rows"][0]["forecast_year_cents"] == 1_195_500

    revisions = run_json(db_path, capsys, "budgets", "revisions", "2027")
    assert [row["kind"] for row in revisions][-2:] == ["approved", "line_set"]

    locked = run_json(db_path, capsys, "budgets", "lock", "2027")
    assert locked["status"] == "locked"
    code, _out, err = run_captured(
        db_path,
        capsys,
        "budgets",
        "actual",
        "2027",
        "HALL-A",
        "ENERGY",
        "--month",
        "3",
        "--amount-cents",
        "1",
    )
    assert code != 0
    assert "locked" in err


def test_import_rejects_bad_file(
    db_path: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_json(db_path, capsys, "budgets", "centre", "add", "HALL-A", "Hall A")
    run_json(db_path, capsys, "budgets", "create", "2027")
    run_json(
        db_path,
        capsys,
        "budgets",
        "line-annual",
        "2027",
        "HALL-A",
        "ENERGY",
        "--annual-cents",
        "120000",
    )
    run_json(db_path, capsys, "budgets", "approve", "2027")

    bad_header = tmp_path / "bad.csv"
    bad_header.write_text("centre,amount\nHALL-A,100\n", encoding="utf-8")
    code, _out, err = run_captured(db_path, capsys, "budgets", "import", "2027", str(bad_header))
    assert code != 0
    assert "header" in err

    bad_amount = tmp_path / "bad2.csv"
    bad_amount.write_text(
        "centre,category,month,amount_cents\nHALL-A,ENERGY,1,10.50\n", encoding="utf-8"
    )
    code, _out, err = run_captured(db_path, capsys, "budgets", "import", "2027", str(bad_amount))
    assert code != 0
    assert "whole numbers" in err

    code, _out, err = run_captured(
        db_path, capsys, "budgets", "import", "2027", str(tmp_path / "missing.csv")
    )
    assert code != 0
    assert "cannot read" in err
