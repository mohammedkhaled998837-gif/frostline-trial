"""CLI tests for the returns command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.returns_schema import apply_returns_schema
from helpers import seed_chamber, seed_customer, seed_location, seed_product


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_returns_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    seed_location(conn, chamber, "Q-01", kind="quarantine")
    seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(conn, "ACME")
    seed_product(conn, customer, "SKU-1", temp_class="frozen")
    conn.close()
    return str(path)


def test_returns_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    rma = run_json(
        db_path,
        capsys,
        "returns",
        "authorize",
        "ACME",
        "--reason",
        "damaged in transit",
        "--line",
        "SKU-1:10:12.50",
        "--restock-fee-percent",
        "10",
    )
    number = rma["number"]
    assert rma["status"] == "authorized"
    assert rma["lines"][0]["unit_value_cents"] == 1250

    received = run_json(
        db_path,
        capsys,
        "returns",
        "receive",
        number,
        "SKU-1",
        "10",
        "--location",
        "Q-01",
    )
    assert received["status"] == "received"

    inspected = run_json(
        db_path,
        capsys,
        "returns",
        "inspect",
        number,
        "SKU-1",
        "restock",
        "8",
        "--expiry",
        "2027-06-01",
        "--to",
        "A-01-1",
    )
    assert inspected["suggested_credit_cents"] == 9000  # 8*1250 less 10%

    run_json(
        db_path,
        capsys,
        "returns",
        "inspect",
        number,
        "SKU-1",
        "dispose",
        "2",
        "--reason",
        "crushed",
    )
    closed = run_json(db_path, capsys, "returns", "close", number)
    assert closed["status"] == "closed"

    shown = run_json(db_path, capsys, "returns", "show", number)
    assert shown["restocked_qty"] == 8
    assert shown["disposed_qty"] == 2

    listed = run_json(db_path, capsys, "returns", "list", "--customer", "ACME")
    assert [row["number"] for row in listed] == [number]

    aging = run_json(db_path, capsys, "returns", "report", "--aging")
    assert aging["open_count"] == 0

    summary = run_json(db_path, capsys, "returns", "report")
    assert summary["closed_count"] == 1
    assert summary["suggested_credit_cents"] == 9000


def test_returns_cli_human_output_and_errors(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        run(
            db_path,
            "returns",
            "authorize",
            "ACME",
            "--reason",
            "x",
            "--line",
            "SKU-1:2",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "RMA-" in out
    assert "SKU-1" in out

    # Unknown RMA exits 3 (not found); bad line spec exits 2 (validation).
    assert run(db_path, "returns", "show", "RMA-2026-9999") == 3
    capsys.readouterr()
    assert (
        run(
            db_path,
            "returns",
            "authorize",
            "ACME",
            "--reason",
            "x",
            "--line",
            "SKU-1",
        )
        == 2
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "returns",
            "authorize",
            "ACME",
            "--reason",
            "x",
            "--line",
            "SKU-1:two",
        )
        == 2
    )


def test_returns_cli_cancel(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    rma = run_json(
        db_path,
        capsys,
        "returns",
        "authorize",
        "ACME",
        "--reason",
        "x",
        "--line",
        "SKU-1:1",
    )
    cancelled = run_json(
        db_path,
        capsys,
        "returns",
        "cancel",
        rma["number"],
        "--reason",
        "customer kept goods",
    )
    assert cancelled["status"] == "cancelled"
