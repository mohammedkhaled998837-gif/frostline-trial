"""CLI tests for the forecast group, driven through frostline.cli.main."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product
from test_forecast import AS_OF, seed_history


@pytest.fixture()
def seeded_db(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    customer_id = seed_customer(conn)
    product_id = seed_product(conn, customer_id, "SKU-1")
    seed_history(conn, customer_id, product_id, 28, lambda _d, _i: 10)
    chamber_id = seed_chamber(conn)
    location_id = seed_location(conn, chamber_id)
    lot_id = seed_lot(conn, product_id)
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, updated_at) "
        "VALUES (?, ?, 30, 0, '2026-12-26T00:00:00Z')",
        (lot_id, location_id),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_demand_json(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(
        seeded_db,
        "forecast",
        "demand",
        "--as-of",
        AS_OF.isoformat(),
        "--history-days",
        "28",
        "--json",
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["forecasts"][0]["forecast_total_units"] == 140.0
    assert payload["forecasts"][0]["risk"] == "high"


def test_demand_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, "forecast", "demand", "--as-of", AS_OF.isoformat())
    assert code == 0
    out = capsys.readouterr().out
    assert "ACME:SKU-1" in out
    assert "high risk" in out


def test_stockout_and_replenishment_json(
    seeded_db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run(
        seeded_db,
        "forecast",
        "stockout",
        "--as-of",
        AS_OF.isoformat(),
        "--history-days",
        "28",
        "--json",
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["products_at_risk"] == 1
    assert payload["at_risk"][0]["days_of_cover"] == 3

    code = run(
        seeded_db,
        "forecast",
        "replenishment",
        "--as-of",
        AS_OF.isoformat(),
        "--history-days",
        "28",
        "--target-cover-days",
        "21",
        "--json",
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["suggestions"][0]["suggested_units"] == 180


def test_backtest_json(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(
        seeded_db,
        "forecast",
        "backtest",
        "--as-of",
        AS_OF.isoformat(),
        "--history-days",
        "28",
        "--holdout-days",
        "7",
        "--json",
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["model"]["mae_units"] == 0.0


def test_unknown_sku_exit_code(seeded_db: str) -> None:
    code = run(seeded_db, "forecast", "demand", "--sku", "NOPE-1", "--json")
    assert code != 0
