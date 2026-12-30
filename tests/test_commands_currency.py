"""CLI tests for the currency command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_json
from frostline import billing
from frostline import db as db_module
from frostline.currency_schema import apply_currency_schema
from test_currency import make_card, seed_activity


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_currency_schema(conn)
    seed_activity(conn)
    make_card(conn)
    conn.close()
    return str(path)


def test_currency_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    usd = run_json(
        db_path, capsys, "currency", "add", "USD", "US dollar", "--minor-units", "2", "--base"
    )
    assert usd["is_base"] is True  # type: ignore[index]
    assert usd["minor_units"] == 2  # type: ignore[index]
    run_json(db_path, capsys, "currency", "add", "EUR", "Euro", "--minor-units", "2")
    rate = run_json(
        db_path,
        capsys,
        "currency",
        "fx",
        "add",
        "EUR",
        "USD",
        "108",
        "100",
        "--valid-from",
        "2026-01-01",
        "--source",
        "ECB reference",
    )
    assert rate["from_currency_code"] == "EUR"  # type: ignore[index]

    conn = db_module.connect(db_path)
    card_id = int(billing.list_rate_cards(conn)[0]["id"])
    conn.close()
    assigned = run_json(db_path, capsys, "currency", "rate-card", "assign", str(card_id), "EUR")
    assert assigned["effective_currency_code"] == "EUR"  # type: ignore[index]

    converted = run_json(
        db_path,
        capsys,
        "currency",
        "convert",
        "15000",
        "EUR",
        "USD",
        "--on-date",
        "2026-01-15",
    )
    assert converted["converted_cents"] == 16_200  # type: ignore[index]
    assert converted["converted_display"] == "USD 162.00"  # type: ignore[index]

    preview = run_json(
        db_path,
        capsys,
        "invoice",
        "preview",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-10",
    )
    assert preview["currency_code"] == "EUR"  # type: ignore[index]
    assert preview["total_base_cents"] == 17_820  # type: ignore[index]

    listing = run_json(db_path, capsys, "currency", "list")
    assert [row["code"] for row in listing] == ["USD", "EUR"]  # type: ignore[union-attr]
    fx_listing = run_json(db_path, capsys, "currency", "fx", "list", "--from-code", "EUR")
    assert len(fx_listing) == 1  # type: ignore[arg-type]

    report = run_json(db_path, capsys, "currency", "report", "revaluation", "--as-of", "2026-01-31")
    assert report["invoices"] == 0  # type: ignore[index]
    exposure = run_json(db_path, capsys, "currency", "report", "exposure")
    assert exposure["currencies"] == 0  # type: ignore[index]
