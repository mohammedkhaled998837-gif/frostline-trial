"""CLI tests for the contracts command group."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.contracts_schema import apply_contracts_schema
from test_contracts import make_card, seed_activity


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn: sqlite3.Connection = db_module.connect(path)
    apply_contracts_schema(conn)
    seed_activity(conn)
    make_card(conn)
    conn.close()
    return str(path)


def test_contracts_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    contract = run_json(
        db_path,
        capsys,
        "contracts",
        "create",
        "ACME",
        "--valid-from",
        "2026-01-01",
        "--valid-to",
        "2026-12-31",
        "--committed-units",
        "100",
        "--shortfall-fee-bps",
        "5000",
        "--sla-reference",
        "SLA-GOLD",
    )
    number = contract["number"]  # type: ignore[index]
    assert contract["status"] == "draft"  # type: ignore[index]
    contract = run_json(
        db_path,
        capsys,
        "contracts",
        "tier",
        "add",
        number,
        "--min-unit-days",
        "2000",
        "--storage",
        "0.08",
        "--picking",
        "0.25",
    )
    assert contract["tiers"][0]["storage_cents_per_unit_day"] == 8  # type: ignore[index]
    contract = run_json(db_path, capsys, "contracts", "activate", number)
    assert contract["status"] == "active"  # type: ignore[index]

    listed = run_json(db_path, capsys, "contracts", "list", "--customer", "ACME")
    assert [row["number"] for row in listed] == [number]  # type: ignore[union-attr]

    report = run_json(
        db_path, capsys, "contracts", "report", "shortfall", number, "--month", "2026-01"
    )
    assert report["shortfall_unit_days"] == 840  # type: ignore[index]
    assert report["shortfall_fee_cents"] == 3360  # type: ignore[index]

    summary = run_json(db_path, capsys, "contracts", "report", "summary", "--on-date", "2026-12-01")
    assert summary["counts"]["active"] == 1  # type: ignore[index]
    assert summary["expiring"][0]["number"] == number  # type: ignore[index]

    renewed = run_json(
        db_path,
        capsys,
        "contracts",
        "renew",
        number,
        "--valid-from",
        "2027-01-01",
        "--valid-to",
        "2027-12-31",
    )
    assert renewed["renewed_from_number"] == number  # type: ignore[index]
    assert renewed["tiers"][0]["picking_cents_per_unit"] == 25  # type: ignore[index]

    # Human output renders without --json too.
    assert run(db_path, "contracts", "show", number) == 0
    capsys.readouterr()
    assert run(db_path, "contracts", "report", "summary") == 0
