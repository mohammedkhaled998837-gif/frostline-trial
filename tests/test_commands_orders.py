"""CLI tests for ``frostline order ...`` against a real database file."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module

TS = "2026-12-01T08:00:00Z"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.execute(
        "INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES (1, 'FZ-01', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO locations (id, chamber_id, code, aisle, rack, level, "
        "capacity_units, created_at) VALUES (1, 1, 'FZ-A01-1', 'A', '01', '1', 1000, ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO customers (id, code, name, created_at) VALUES (1, 'ACME', 'Acme Foods', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO products (id, customer_id, sku, name, created_at) "
        "VALUES (1, 1, 'PEAS-1KG', 'Frozen peas 1kg', ?)",
        (TS,),
    )
    conn.execute(
        "INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at, "
        "created_at) VALUES (1, 1, 'L1', '2027-06-01', ?, ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
        "updated_at) VALUES (1, 1, 50, 0, ?)",
        (TS,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_full_order_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "order",
            "create",
            "ORD-1",
            "--customer",
            "ACME",
            "--line",
            "PEAS-1KG:20",
            "--ship-at",
            "2026-12-28",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "ORD-1" in out and "draft" in out

    assert run(db_path, "order", "confirm", "ORD-1", "--json") == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["status"] == "confirmed"
    allocation_id = detail["lines"][0]["allocations"][0]["id"]
    assert detail["lines"][0]["qty_reserved"] == 20

    assert run(db_path, "order", "pick-list", "ORD-1") == 0
    out = capsys.readouterr().out
    assert "FZ-A01-1" in out and "L1" in out

    assert run(db_path, "order", "pick", "ORD-1", str(allocation_id)) == 0
    capsys.readouterr()
    assert run(db_path, "order", "pack", "ORD-1") == 0
    capsys.readouterr()
    assert (
        run(
            db_path,
            "order",
            "ship",
            "ORD-1",
            "--carrier",
            "ColdTruck",
            "--tracking",
            "TRK-9",
            "--json",
        )
        == 0
    )
    detail = json.loads(capsys.readouterr().out)
    assert detail["status"] == "shipped"
    assert detail["qty_shipped"] == 20
    assert detail["tracking"] == "TRK-9"

    assert run(db_path, "order", "deliver", "ORD-1") == 0
    assert "delivered" in capsys.readouterr().out

    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT qty_units, reserved_units FROM stock").fetchone()
    assert row == (30, 0)
    conn.close()


def test_list_overdue_and_fill_rate(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "order",
            "create",
            "ORD-LATE",
            "--customer",
            "ACME",
            "--line",
            "PEAS-1KG:5",
            "--ship-at",
            "2026-12-20T06:00:00Z",
            "--priority",
            "3",
        )
        == 0
    )
    capsys.readouterr()
    assert run(db_path, "order", "confirm", "ORD-LATE") == 0
    capsys.readouterr()

    assert run(db_path, "order", "list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["reference"] == "ORD-LATE"
    assert rows[0]["qty_ordered"] == 5

    assert run(db_path, "order", "overdue", "--as-of", "2026-12-21T06:00:00Z", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["hours_overdue"] == 24.0

    assert run(db_path, "order", "fill-rate", "--customer", "ACME", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["fill_rate_pct"] is None


def test_partial_confirm_and_cancel_via_cli(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        run(
            db_path,
            "order",
            "create",
            "ORD-BIG",
            "--customer",
            "ACME",
            "--line",
            "PEAS-1KG:80",
        )
        == 0
    )
    capsys.readouterr()
    # All-or-nothing confirm fails cleanly with the stock exit code.
    assert run(db_path, "order", "confirm", "ORD-BIG") == 6
    assert "insufficient stock" in capsys.readouterr().err

    assert run(db_path, "order", "confirm", "ORD-BIG", "--partial") == 0
    out = capsys.readouterr().out
    assert "SHORT" in out and "short 30" in out

    assert run(db_path, "order", "cancel", "ORD-BIG", "--reason", "too big", "--json") == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["status"] == "cancelled"
    assert detail["released_units"] == 50


def test_cli_errors_are_clean(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "order", "show", "ORD-MISSING") == 3
    assert "not found" in capsys.readouterr().err
    assert (
        run(
            db_path,
            "order",
            "create",
            "ORD-1",
            "--customer",
            "ACME",
            "--line",
            "PEAS-1KG",
        )
        == 2
    )
    assert "SKU:QTY" in capsys.readouterr().err
