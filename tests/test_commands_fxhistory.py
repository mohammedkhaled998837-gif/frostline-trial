"""CLI tests for the ``fx-history`` group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.fxhistory_schema import apply_fxhistory_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_fxhistory_schema(conn)
    conn.close()
    return str(path)


def test_fx_history_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "fx-history",
        "record",
        "EUR",
        "USD",
        "2026-12-24",
        "1.0850",
        "--source",
        "ECB",
    )
    assert created["pair"] == "EUR/USD"
    assert created["rate"] == "1.085"

    run_json(db_path, capsys, "fx-history", "record", "EUR", "USD", "2026-12-29", "1.0900")
    run_json(db_path, capsys, "fx-history", "record", "GBP", "USD", "2026-12-24", "1.2700")

    listed = run_json(db_path, capsys, "fx-history", "list", "--base", "EUR")
    assert [entry["date"] for entry in listed] == ["2026-12-29", "2026-12-24"]

    shown = run_json(db_path, capsys, "fx-history", "show", "EUR", "USD", "2026-12-24")
    assert shown["source"] == "ECB"

    pairs = run_json(db_path, capsys, "fx-history", "pairs")
    assert [(entry["pair"], entry["rates"]) for entry in pairs] == [("EUR/USD", 2), ("GBP/USD", 1)]

    corrected = run_json(
        db_path, capsys, "fx-history", "correct", "EUR", "USD", "2026-12-24", "--rate", "1.0860"
    )
    assert corrected["changed"] == ["rate"]
    assert corrected["rate"] == "1.086"

    looked_up = run_json(db_path, capsys, "fx-history", "lookup", "EUR", "USD", "2026-12-27")
    assert looked_up["date"] == "2026-12-24"
    assert looked_up["age_days"] == 3
    assert looked_up["exact_match"] is False

    converted = run_json(
        db_path, capsys, "fx-history", "convert", "1000", "EUR", "USD", "2026-12-27"
    )
    assert converted["result"] == "1086.00"
    assert converted["result_exact"] == "1086"

    deleted = run_json(db_path, capsys, "fx-history", "delete", "GBP", "USD", "2026-12-24")
    assert deleted["deleted"] is True
    remaining = run_json(db_path, capsys, "fx-history", "pairs")
    assert [entry["pair"] for entry in remaining] == ["EUR/USD"]


def test_fx_history_cli_refusals(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "fx-history", "record", "EUR", "USD", "2026-12-24", "1.0850")

    code, _, err = run_captured(
        db_path, capsys, "fx-history", "record", "EUR", "USD", "2026-12-24", "1.0900"
    )
    assert code == 4
    assert "already has a reference rate" in err

    code, _, err = run_captured(db_path, capsys, "fx-history", "lookup", "EUR", "USD", "2026-12-20")
    assert code == 3
    assert "not found" in err

    code, _, err = run_captured(
        db_path, capsys, "fx-history", "lookup", "EUR", "USD", "2026-12-27", "--max-age-days", "2"
    )
    assert code == 5
    assert "over the 2-day bound" in err

    code, _, err = run_captured(
        db_path, capsys, "fx-history", "record", "EUR", "EUR", "2026-12-25", "1"
    )
    assert code == 2
    assert "two different currencies" in err

    code, _, err = run_captured(
        db_path, capsys, "fx-history", "record", "EUR", "USD", "2026-12-25", "1,0850"
    )
    assert code == 2
    assert "exact decimal" in err
