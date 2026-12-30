"""CLI tests for the pallets command group."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.pallets_schema import apply_pallets_schema
from helpers import seed_customer


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_pallets_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    conn.close()
    return str(path)


def test_pallet_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    pallet_type = run_json(
        db_path,
        capsys,
        "pallets",
        "type",
        "add",
        "EUR",
        "EUR exchange pallet",
        "--deposit",
        "12.50",
    )
    assert pallet_type["code"] == "EUR"  # type: ignore[index]
    assert pallet_type["deposit_cents"] == 1250  # type: ignore[index]

    received = run_json(
        db_path,
        capsys,
        "pallets",
        "move",
        "EUR",
        "received_in",
        "100",
        "--at",
        "2026-11-01T08:00:00Z",
    )
    assert received["stock_on_hand"] == 100  # type: ignore[index]

    shipped = run_json(
        db_path,
        capsys,
        "pallets",
        "move",
        "EUR",
        "shipped_out",
        "40",
        "--customer",
        "ACME",
        "--reference-kind",
        "order",
        "--reference-code",
        "ORD-1001",
        "--at",
        "2026-11-02T08:00:00Z",
    )
    assert shipped["customer_balance"] == 40  # type: ignore[index]
    assert shipped["stock_on_hand"] == 60  # type: ignore[index]

    run_json(
        db_path,
        capsys,
        "pallets",
        "move",
        "EUR",
        "returned",
        "35",
        "--customer",
        "ACME",
        "--at",
        "2026-11-20T08:00:00Z",
    )

    balance = run_json(db_path, capsys, "pallets", "balance", "ACME")
    assert balance[0]["balance"] == 5  # type: ignore[index]
    assert balance[0]["liability_cents"] == 6250  # type: ignore[index]

    liability = run_json(db_path, capsys, "pallets", "liability")
    assert liability["owed_by_customers_cents"] == 6250  # type: ignore[index]
    assert liability["owed_to_customers_cents"] == 0  # type: ignore[index]

    aging = run_json(db_path, capsys, "pallets", "aging", "--as-of", "2026-12-26")
    assert aging["total_outstanding"] == 5  # type: ignore[index]
    assert aging["rows"][0]["oldest_shipped_on"] == "2026-11-02"  # type: ignore[index]

    stock = run_json(db_path, capsys, "pallets", "stock", "EUR")
    assert stock["stock_on_hand"] == 95  # type: ignore[index]

    verify = run_json(db_path, capsys, "pallets", "verify")
    assert verify["ok"] is True  # type: ignore[index]
    assert verify["movements_checked"] == 3  # type: ignore[index]


def test_cli_type_list_and_non_exchangeable(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(
        db_path, capsys, "pallets", "type", "add", "ONE-WAY", "Disposable", "--non-exchangeable"
    )
    run_json(db_path, capsys, "pallets", "move", "ONE-WAY", "received_in", "500")
    rows = run_json(db_path, capsys, "pallets", "type", "list")
    assert rows[0]["code"] == "ONE-WAY"  # type: ignore[index]
    assert rows[0]["exchangeable"] is False  # type: ignore[index]
    assert rows[0]["stock_on_hand"] == 500  # type: ignore[index]
    # Human output renders without error too.
    assert run(db_path, "pallets", "type", "list") == 0
    assert "ONE-WAY" in capsys.readouterr().out


def test_cli_registry_and_listing_paths(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "pallets", "type", "add", "EUR", "EUR pallet", "--deposit", "10")
    shown = run_json(db_path, capsys, "pallets", "type", "show", "EUR")
    assert shown["deposit_cents"] == 1000  # type: ignore[index]
    updated = run_json(
        db_path,
        capsys,
        "pallets",
        "type",
        "update",
        "EUR",
        "--deposit",
        "12",
        "--name",
        "EUR exchange pallet",
    )
    assert updated["deposit_cents"] == 1200  # type: ignore[index]
    assert updated["name"] == "EUR exchange pallet"  # type: ignore[index]

    run_json(db_path, capsys, "pallets", "move", "EUR", "received_in", "20")
    run_json(db_path, capsys, "pallets", "move", "EUR", "shipped_out", "6", "--customer", "BETA")

    movements = run_json(
        db_path,
        capsys,
        "pallets",
        "movements",
        "--type",
        "EUR",
        "--customer",
        "BETA",
        "--kind",
        "shipped_out",
    )
    assert len(movements) == 1  # type: ignore[arg-type]
    assert movements[0]["qty"] == 6  # type: ignore[index]

    all_stock = run_json(db_path, capsys, "pallets", "stock")
    assert all_stock[0]["stock_on_hand"] == 14  # type: ignore[index]

    all_balances = run_json(db_path, capsys, "pallets", "balance", "--type", "EUR")
    assert all_balances[0]["customer_code"] == "BETA"  # type: ignore[index]
    assert all_balances[0]["liability_cents"] == 7200  # type: ignore[index]

    retired = run_json(db_path, capsys, "pallets", "type", "retire", "EUR")
    assert retired["status"] == "retired"  # type: ignore[index]
    assert run(db_path, "pallets", "move", "EUR", "received_in", "1") == 5
    capsys.readouterr()


def test_cli_error_exit_codes(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_json(db_path, capsys, "pallets", "type", "add", "EUR", "EUR pallet", "--deposit", "10")
    run_json(db_path, capsys, "pallets", "move", "EUR", "received_in", "5")
    # Shipping more than stock: InsufficientStockError exit code.
    assert run(db_path, "pallets", "move", "EUR", "shipped_out", "6", "--customer", "ACME") == 6
    capsys.readouterr()
    # Write-off without a reason: ValidationError exit code.
    assert run(db_path, "pallets", "move", "EUR", "damaged", "1") == 2
    capsys.readouterr()
    # Unknown pallet type: NotFoundError exit code.
    assert run(db_path, "pallets", "move", "CHEP", "received_in", "1") == 3
    capsys.readouterr()


def test_cli_verify_reports_violation_with_exit_1(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run_json(db_path, capsys, "pallets", "type", "add", "EUR", "EUR pallet")
    run_json(
        db_path,
        capsys,
        "pallets",
        "move",
        "EUR",
        "received_in",
        "10",
        "--at",
        "2026-12-10T08:00:00Z",
    )
    run_json(
        db_path,
        capsys,
        "pallets",
        "move",
        "EUR",
        "shipped_out",
        "10",
        "--customer",
        "ACME",
        "--at",
        "2026-12-05T08:00:00Z",
    )
    assert run(db_path, "pallets", "verify", "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert len(report["violations"]) == 1
