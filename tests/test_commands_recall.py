"""CLI tests for the recall command group."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import cli
from frostline import db as db_module
from frostline.recall_schema import apply_recall_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_order,
    seed_product,
    seed_stock_row,
)


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_recall_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    location = seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(conn, "ACME")
    product = seed_product(conn, customer, "SKU-1", temp_class="frozen")
    lot = seed_lot(conn, product, "LOT-1", expiry_date="2027-02-01")
    seed_stock_row(conn, lot_id=lot, location_id=location, qty=70)
    order = seed_order(conn, customer, "ORD-1", status="shipped")
    line = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 30, 30, 30)",
        (order, product),
    ).lastrowid
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 30, 'shipped', '2026-12-20T09:00:00Z')",
        (line, lot, location),
    )
    conn.execute(
        "INSERT INTO return_authorizations (number, customer_id, status, reason, "
        "authorized_at, created_at, updated_at) VALUES ('RMA-2026-0003', ?, "
        "'received', 'recall', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', "
        "'2026-12-26T00:00:00Z')",
        (customer,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_recall_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    opened = run_json(
        db_path,
        capsys,
        "recall",
        "open",
        "ACME",
        "SKU-1",
        "--reason",
        "listeria test positive",
        "--severity",
        "critical",
        "--lot",
        "LOT-1",
    )
    number = opened["number"]
    assert opened["outstanding_units"] == 30

    contained = run_json(db_path, capsys, "recall", "contain", number)
    assert contained["status"] == "contained"
    assert contained["lots"][0]["current_lot_status"] == "quarantine"

    notified = run_json(db_path, capsys, "recall", "notify", number)
    assert notified["exposures"][0]["notified_at"]

    recovered = run_json(
        db_path,
        capsys,
        "recall",
        "recover",
        number,
        "ACME",
        "ORD-1",
        "LOT-1",
        "returned",
        "30",
        "--reference",
        "RMA-2026-0003",
    )
    assert recovered["outstanding_units"] == 0

    closed = run_json(db_path, capsys, "recall", "close", number)
    assert closed["status"] == "closed"

    summary = run_json(db_path, capsys, "recall", "report", number)
    assert summary["recovery_rate_bp"] == 10000

    listing = run_json(db_path, capsys, "recall", "list", "--status", "closed")
    assert [row["number"] for row in listing] == [number]


def test_recall_report_variants(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    opened = run_json(db_path, capsys, "recall", "open", "ACME", "SKU-1", "--reason", "label error")
    number = opened["number"]
    notifications = run_json(
        db_path, capsys, "recall", "report", number, "--notifications", "--unnotified"
    )
    assert notifications["customer_count"] == 1
    exposure = run_json(db_path, capsys, "recall", "report", number, "--exposure")
    assert exposure["customers"][0]["outstanding_units"] == 30
    aging = run_json(db_path, capsys, "recall", "report", "--aging")
    assert aging["open_count"] == 1
    # Human-readable output also works.
    assert run(db_path, "recall", "show", number) == 0
    out = capsys.readouterr().out
    assert number in out
    assert "Affected lots" in out


def test_recall_cli_errors(db_path: str) -> None:
    assert run(db_path, "recall", "show", "REC-2026-9999") != 0
    assert run(db_path, "recall", "report") != 0
    opened_exit = run(
        db_path, "recall", "open", "ACME", "SKU-1", "--reason", "x", "--lot", "LOT-99"
    )
    assert opened_exit != 0


def test_recall_tables_absent_is_typed(tmp_path: Path) -> None:
    path = tmp_path / "plain.db"
    conn: sqlite3.Connection = db_module.connect(path)
    # Simulate a pre-migration database whether or not the recall
    # migration has been wired yet.
    for table in ("recall_recoveries", "recall_exposures", "recall_lots", "recalls"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    conn.close()
    assert cli.main(["--db", str(path), "recall", "list"]) != 0
