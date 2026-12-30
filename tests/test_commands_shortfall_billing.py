"""CLI tests for contracts shortfall billing leaves."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.contracts_schema import apply_contracts_schema
from frostline.shortfall_billing_schema import apply_shortfall_billing_schema
from test_contracts import make_card, seed_activity


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn: sqlite3.Connection = db_module.connect(path)
    apply_contracts_schema(conn)
    apply_shortfall_billing_schema(conn)
    seed_activity(conn)
    make_card(conn)
    conn.close()
    return str(path)


def test_shortfall_billing_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    contract = run_json(
        db_path,
        capsys,
        "contracts",
        "create",
        "ACME",
        "--valid-from",
        "2026-01-01",
        "--valid-to",
        "2026-01-31",
        "--committed-units",
        "100",
        "--shortfall-fee-bps",
        "5000",
    )
    number = contract["number"]  # type: ignore[index]
    run_json(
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
    run_json(db_path, capsys, "contracts", "activate", number)

    preview = run_json(
        db_path,
        capsys,
        "contracts",
        "bill-preview",
        "ACME",
        "--from",
        "2026-01-01",
        "--to",
        "2026-01-31",
    )
    assert preview["total_cents"] == 3360  # type: ignore[index]
    assert preview["contract_month_count"] == 1  # type: ignore[index]

    unbilled = run_json(
        db_path, capsys, "contracts", "unbilled", "--customer", "ACME", "--as-of", "2026-02-15"
    )
    assert unbilled["total_cents"] == 3360  # type: ignore[index]

    invoice = run_json(
        db_path,
        capsys,
        "invoice",
        "generate",
        "ACME",
        "--start",
        "2026-01-01",
        "--end",
        "2026-01-31",
    )
    invoice_number = invoice["number"]  # type: ignore[index]
    assert any(line["kind"] == "shortfall" for line in invoice["lines"])  # type: ignore[index]

    billed = run_json(db_path, capsys, "contracts", "billed", "--customer", "ACME")
    assert len(billed) == 1  # type: ignore[arg-type]
    assert billed[0]["invoice_number"] == invoice_number  # type: ignore[index]
    assert billed[0]["charge_cents"] == 3360  # type: ignore[index]

    # Release is refused while the invoice is live, then works after void.
    assert run(db_path, "contracts", "release", invoice_number) != 0
    capsys.readouterr()
    run_json(db_path, capsys, "invoice", "void", invoice_number)
    released = run_json(
        db_path, capsys, "contracts", "release", invoice_number, "--reason", "wrong period"
    )
    assert released["released_count"] == 1  # type: ignore[index]
    unbilled = run_json(
        db_path, capsys, "contracts", "unbilled", "--customer", "ACME", "--as-of", "2026-02-15"
    )
    assert unbilled["total_cents"] == 3360  # type: ignore[index]
