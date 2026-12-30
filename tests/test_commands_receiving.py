"""CLI tests for ``frostline receipt ...`` against a real database file."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline.timeutil import today_utc

FUTURE_EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
TODAY = today_utc().isoformat()
YESTERDAY = (today_utc() - timedelta(days=1)).isoformat()
TOMORROW = (today_utc() + timedelta(days=1)).isoformat()


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ1', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, '2026-01-01T00:00:00Z')"
    )
    chamber_id = conn.execute("SELECT id FROM chambers").fetchone()["id"]
    for code, kind, capacity in (
        ("FZ-A01", "pallet", 100),
        ("FZ-Q01", "quarantine", 50),
    ):
        conn.execute(
            "INSERT INTO locations (chamber_id, code, kind, capacity_units, "
            "created_at) VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
            (chamber_id, code, kind, capacity),
        )
    conn.execute(
        "INSERT INTO customers (code, name, created_at) "
        "VALUES ('ACME', 'Acme Foods', '2026-01-01T00:00:00Z')"
    )
    customer_id = conn.execute("SELECT id FROM customers").fetchone()["id"]
    # The operator states which chamber kinds this product may enter
    # (from the product specification); putaway refuses to guess.
    conn.execute(
        "INSERT INTO products (customer_id, sku, name, temp_class, "
        "allowed_chamber_kinds, created_at) "
        "VALUES (?, 'PEAS', 'Frozen peas', 'frozen', 'freezer', "
        "'2026-01-01T00:00:00Z')",
        (customer_id,),
    )
    conn.commit()
    conn.close()
    return str(path)


def create_receipt(db_path: str, reference: str = "RCV-1") -> None:
    code = run(
        db_path,
        "receipt",
        "create",
        reference,
        "--customer",
        "ACME",
        "--expected-at",
        TODAY,
        "--dock-door",
        "D3",
        "--line",
        f"PEAS:L100:40:{FUTURE_EXPIRY}",
    )
    assert code == 0


def test_create_and_show_json(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    create_receipt(db_path)
    capsys.readouterr()
    assert run(db_path, "receipt", "show", "rcv-1", "--json") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["reference"] == "RCV-1"
    assert summary["status"] == "expected"
    assert summary["lines"][0]["sku"] == "PEAS"
    assert summary["totals"]["expected_qty"] == 40


def test_create_bad_line_spec(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(
        db_path,
        "receipt",
        "create",
        "RCV-9",
        "--customer",
        "ACME",
        "--line",
        "PEAS-L100-40",
    )
    assert code == 2
    assert "--line must look like" in capsys.readouterr().err


def test_full_receiving_flow_human_output(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    create_receipt(db_path)
    assert run(db_path, "receipt", "arrive", "RCV-1") == 0
    assert run(db_path, "receipt", "start", "RCV-1") == 0
    capsys.readouterr()
    code = run(
        db_path,
        "receipt",
        "receive",
        "RCV-1",
        "--line",
        "1",
        "--qty",
        "35",
        "--location",
        "FZ-A01",
        "--damaged",
        "5",
        "--damaged-location",
        "FZ-Q01",
        "--damage-reason",
        "crushed cases",
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "received 35/40" in out
    assert "progress 100.0%" in out
    assert "quarantined as lot L100-DMG in FZ-Q01" in out
    assert run(db_path, "receipt", "complete", "RCV-1") == 0
    out = capsys.readouterr().out
    assert "completed" in out
    assert "Totals: expected 40, received 35, damaged 5" in out


def test_receive_before_start_exit_code(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    create_receipt(db_path)
    capsys.readouterr()
    code = run(
        db_path,
        "receipt",
        "receive",
        "RCV-1",
        "--line",
        "1",
        "--qty",
        "1",
        "--location",
        "FZ-A01",
    )
    assert code == 5
    assert "error:" in capsys.readouterr().err


def test_unknown_receipt_exit_code(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "receipt", "show", "RCV-404") == 3
    assert "not found" in capsys.readouterr().err


def test_add_line_list_schedule_and_cancel(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    create_receipt(db_path)
    code = run(
        db_path,
        "receipt",
        "add-line",
        "RCV-1",
        "--sku",
        "PEAS",
        "--lot",
        "L200",
        "--qty",
        "10",
        "--expiry",
        FUTURE_EXPIRY,
        "--json",
    )
    assert code == 0
    capsys.readouterr()
    assert run(db_path, "receipt", "list", "--customer", "ACME", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["expected_qty"] == 50
    assert run(db_path, "receipt", "schedule", "--json") == 0
    schedule = json.loads(capsys.readouterr().out)
    assert schedule[0]["reference"] == "RCV-1"
    assert schedule[0]["overdue"] is False
    assert run(db_path, "receipt", "cancel", "RCV-1", "--reason", "no truck") == 0
    assert "cancelled" in capsys.readouterr().out


def test_suggest_putaway_and_discrepancies_json(
    db_path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    create_receipt(db_path)
    capsys.readouterr()
    assert (
        run(
            db_path,
            "receipt",
            "suggest-putaway",
            "RCV-1",
            "--line",
            "1",
            "--qty",
            "40",
            "--json",
        )
        == 0
    )
    suggestions = json.loads(capsys.readouterr().out)
    assert [entry["location_code"] for entry in suggestions] == ["FZ-A01"]
    assert suggestions[0]["free_units"] == 100
    assert run(db_path, "receipt", "arrive", "RCV-1") == 0
    assert run(db_path, "receipt", "start", "RCV-1") == 0
    assert (
        run(
            db_path,
            "receipt",
            "receive",
            "RCV-1",
            "--line",
            "1",
            "--qty",
            "30",
            "--location",
            "FZ-A01",
        )
        == 0
    )
    assert (
        run(
            db_path,
            "receipt",
            "complete",
            "RCV-1",
            "--short-close",
            "--note",
            "carrier short-shipped",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "receipt",
            "discrepancies",
            "--from",
            YESTERDAY,
            "--to",
            TOMORROW,
            "--json",
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["totals"]["short_qty"] == 10
    assert report["lines"][0]["sku"] == "PEAS"
