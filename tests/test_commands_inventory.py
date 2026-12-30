"""CLI tests for the lot, stock, and movement command groups."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli, temp_max_milli,
            target_milli, status, created_at) VALUES
            (1, 'FZ-01', 'Freezer 1', 'freezer', -25000, -18000, -21000,
                'active', 't');
        INSERT INTO locations (id, chamber_id, code, kind, capacity_units, status,
            created_at) VALUES
            (1, 1, 'FZ-A01', 'pallet', 100, 'active', 't'),
            (2, 1, 'FZ-A02', 'pallet', 10, 'active', 't');
        INSERT INTO customers (id, code, name, created_at) VALUES
            (1, 'ACME', 'Acme Foods', 't');
        INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
            allowed_chamber_kinds, status, created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 'freezer', 'active', 't');
        """
    )
    conn.commit()
    conn.close()
    return str(path)


def add_lot_with_stock(db_path: str, capsys: pytest.CaptureFixture[str], qty: int = 40) -> int:
    lot = run_json(
        db_path,
        capsys,
        "lot",
        "add",
        "--customer",
        "ACME",
        "--sku",
        "PEAS",
        "--lot-code",
        "LOT-1",
        "--expiry",
        "2027-02-01",
        "--received-at",
        "2026-12-01",
    )
    assert isinstance(lot, dict)
    lot_id = int(lot["id"])
    run_json(
        db_path,
        capsys,
        "stock",
        "add",
        "--lot-id",
        str(lot_id),
        "--location",
        "FZ-A01",
        "--qty",
        str(qty),
        "--kind",
        "receive",
        "--reference",
        "RCV-1",
    )
    return lot_id


def test_lot_add_show_list_and_duplicate(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    lot_id = add_lot_with_stock(db_path, capsys)
    shown = run_json(db_path, capsys, "lot", "show", str(lot_id))
    assert isinstance(shown, dict)
    assert shown["lot_code"] == "LOT-1"
    assert shown["on_hand_units"] == 40
    assert shown["locations"][0]["location_code"] == "FZ-A01"

    by_code = run_json(
        db_path,
        capsys,
        "lot",
        "show",
        "--customer",
        "acme",
        "--sku",
        "peas",
        "--lot-code",
        "lot-1",
    )
    assert isinstance(by_code, dict) and by_code["id"] == lot_id

    listed = run_json(db_path, capsys, "lot", "list", "--customer", "ACME")
    assert isinstance(listed, list) and len(listed) == 1

    # Duplicate lot code is a clean conflict, not a traceback.
    assert (
        run(
            db_path,
            "lot",
            "add",
            "--customer",
            "ACME",
            "--sku",
            "PEAS",
            "--lot-code",
            "LOT-1",
        )
        == 4
    )
    assert "already exists" in capsys.readouterr().err
    # --get-or-create returns the existing lot instead.
    again = run_json(
        db_path,
        capsys,
        "lot",
        "add",
        "--customer",
        "ACME",
        "--sku",
        "PEAS",
        "--lot-code",
        "LOT-1",
        "--get-or-create",
    )
    assert isinstance(again, dict) and again["id"] == lot_id


def test_lot_status_and_expiring_commands(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    lot_id = add_lot_with_stock(db_path, capsys, qty=10)
    assert run(db_path, "lot", "status", str(lot_id), "depleted") == 5
    capsys.readouterr()
    held = run_json(
        db_path,
        capsys,
        "lot",
        "status",
        str(lot_id),
        "quarantine",
        "--reason",
        "seal check",
    )
    assert isinstance(held, dict) and held["status"] == "quarantine"

    report = run_json(
        db_path,
        capsys,
        "lot",
        "expiring",
        "--within-days",
        "90",
        "--today",
        "2026-12-26",
    )
    assert isinstance(report, dict)
    assert [entry["lot_code"] for entry in report["expiring"]] == ["LOT-1"]
    assert report["expired"] == []

    assert run(db_path, "lot", "expiring", "--today", "2026-12-26") == 0
    out = capsys.readouterr().out
    assert "Expiring within 30 days" in out
    assert "Already expired (0 units)" in out


def test_stock_move_adjust_remove_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    lot_id = add_lot_with_stock(db_path, capsys, qty=40)
    moved = run_json(
        db_path,
        capsys,
        "stock",
        "move",
        "--lot-id",
        str(lot_id),
        "--from",
        "FZ-A01",
        "--to",
        "FZ-A02",
        "--qty",
        "10",
    )
    assert isinstance(moved, dict)
    assert moved["from"]["qty_units"] == 30
    assert moved["to"]["qty_units"] == 10

    adjusted = run_json(
        db_path,
        capsys,
        "stock",
        "adjust",
        "--lot-id",
        str(lot_id),
        "--location",
        "FZ-A01",
        "--qty",
        "28",
        "--reason",
        "count",
        "--kind",
        "count",
    )
    assert isinstance(adjusted, dict)
    assert adjusted["correction_units"] == -2

    removed = run_json(
        db_path,
        capsys,
        "stock",
        "remove",
        "--lot-id",
        str(lot_id),
        "--location",
        "FZ-A02",
        "--qty",
        "4",
        "--kind",
        "damage",
        "--note",
        "crushed",
    )
    assert isinstance(removed, dict) and removed["qty_units"] == 6

    positions = run_json(db_path, capsys, "stock", "list", "--customer", "ACME")
    assert isinstance(positions, list)
    by_location = {row["location_code"]: row["qty_units"] for row in positions}
    assert by_location == {"FZ-A01": 28, "FZ-A02": 6}


def test_stock_reserve_release_and_plan_fefo(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    lot_id = add_lot_with_stock(db_path, capsys, qty=40)
    reserved = run_json(
        db_path,
        capsys,
        "stock",
        "reserve",
        "--lot-id",
        str(lot_id),
        "--location",
        "FZ-A01",
        "--qty",
        "15",
        "--reference",
        "ORD-1",
    )
    assert isinstance(reserved, dict) and reserved["available_units"] == 25
    released = run_json(
        db_path,
        capsys,
        "stock",
        "release",
        "--lot-id",
        str(lot_id),
        "--location",
        "FZ-A01",
        "--qty",
        "5",
    )
    assert isinstance(released, dict) and released["reserved_units"] == 10

    plan = run_json(
        db_path,
        capsys,
        "stock",
        "plan-fefo",
        "--customer",
        "ACME",
        "--sku",
        "PEAS",
        "--qty",
        "30",
        "--today",
        "2026-12-26",
    )
    assert isinstance(plan, dict)
    assert plan["allocated_units"] == 30
    assert plan["lines"][0]["lot_code"] == "LOT-1"

    # Shortfall without --allow-partial is an insufficient-stock error.
    assert (
        run(
            db_path,
            "stock",
            "plan-fefo",
            "--customer",
            "ACME",
            "--sku",
            "PEAS",
            "--qty",
            "31",
            "--today",
            "2026-12-26",
        )
        == 6
    )
    assert "insufficient stock" in capsys.readouterr().err
    partial = run_json(
        db_path,
        capsys,
        "stock",
        "plan-fefo",
        "--customer",
        "ACME",
        "--sku",
        "PEAS",
        "--qty",
        "31",
        "--today",
        "2026-12-26",
        "--allow-partial",
    )
    assert isinstance(partial, dict) and partial["shortfall_units"] == 1

    assert (
        run(
            db_path,
            "stock",
            "plan-fefo",
            "--customer",
            "ACME",
            "--sku",
            "PEAS",
            "--qty",
            "5",
            "--today",
            "2026-12-26",
        )
        == 0
    )
    assert "FEFO plan for ACME:PEAS: 5 of 5 units" in capsys.readouterr().out


def test_stock_show_views_and_validation(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    lot_id = add_lot_with_stock(db_path, capsys, qty=40)
    product = run_json(db_path, capsys, "stock", "show", "--customer", "ACME", "--sku", "PEAS")
    assert isinstance(product, dict) and product["available_units"] == 40
    customer = run_json(db_path, capsys, "stock", "show", "--customer", "ACME")
    assert isinstance(customer, dict)
    assert customer["totals"]["on_hand_units"] == 40
    location = run_json(db_path, capsys, "stock", "show", "--location", "FZ-A01")
    assert isinstance(location, dict) and location["used_units"] == 40
    by_lot = run_json(db_path, capsys, "stock", "show", "--lot-id", str(lot_id))
    assert isinstance(by_lot, dict) and by_lot["lot_code"] == "LOT-1"

    assert run(db_path, "stock", "show") == 2
    assert "choose one view" in capsys.readouterr().err
    assert run(db_path, "stock", "show", "--customer", "ACME", "--location", "FZ-A01") == 2
    capsys.readouterr()


def test_movement_list_and_verify(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    lot_id = add_lot_with_stock(db_path, capsys, qty=40)
    run_json(
        db_path,
        capsys,
        "stock",
        "move",
        "--lot-id",
        str(lot_id),
        "--from",
        "FZ-A01",
        "--to",
        "FZ-A02",
        "--qty",
        "10",
    )
    movements = run_json(db_path, capsys, "movement", "list", "--lot-id", str(lot_id))
    assert isinstance(movements, list) and len(movements) == 3
    moves = run_json(db_path, capsys, "movement", "list", "--kind", "move")
    assert isinstance(moves, list) and len(moves) == 2

    verified = run_json(db_path, capsys, "movement", "verify")
    assert isinstance(verified, dict) and verified["ok"] is True
    one = run_json(db_path, capsys, "movement", "verify", "--lot-id", str(lot_id))
    assert isinstance(one, dict) and one["total_actual_units"] == 40

    # Drift makes verify exit non-zero so scripts can gate on it.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE stock SET qty_units = qty_units + 1 WHERE lot_id = ?", (lot_id,))
    conn.commit()
    conn.close()
    assert run(db_path, "movement", "verify", "--json") == 1
    drifted = json.loads(capsys.readouterr().out)
    assert drifted["lots_with_drift"] == 1


def test_human_output_tables(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    add_lot_with_stock(db_path, capsys, qty=40)
    assert run(db_path, "stock", "list") == 0
    out = capsys.readouterr().out
    assert "lot_code" in out
    assert "LOT-1" in out
    assert "FZ-A01" in out
    assert run(db_path, "lot", "list", "--expired", "--today", "2026-12-26") == 0
    assert "(no rows)" in capsys.readouterr().out
