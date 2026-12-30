"""CLI tests for the count, damage, and expiry command groups."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run
from counts_helpers import add_lot, add_stock, seed_warehouse
from frostline import db as db_module


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, product_id=1, lot_code="LOT-9")
    add_lot(conn, lot_id=2, product_id=3, lot_code="LOT-3")
    add_stock(conn, lot_id=1, location_id=1, qty=40)
    add_stock(conn, lot_id=2, location_id=1, qty=25)
    conn.close()
    return str(path)


def test_count_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "count", "start", "A-01-1", "--by", "sam", "--json") == 0
    started = json.loads(capsys.readouterr().out)
    count_id = started["id"]
    assert {line["lot_code"] for line in started["lines"]} == {"LOT-9", "LOT-3"}

    assert run(db_path, "count", "blind", str(count_id)) == 0
    blind_out = capsys.readouterr().out
    assert "LOT-9" in blind_out
    assert "expected" not in blind_out

    assert (
        run(
            db_path,
            "count",
            "record",
            str(count_id),
            "--lot",
            "ACME:PEAS:LOT-9",
            "--qty",
            "39",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "count",
            "record",
            str(count_id),
            "--lot",
            "LOT-3",
            "--qty",
            "25",
        )
        == 0
    )
    capsys.readouterr()

    assert run(db_path, "count", "complete", str(count_id), "--json") == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["status"] == "completed"
    assert completed["summary"]["net_variance_units"] == -1

    assert run(db_path, "count", "list", "--status", "completed", "--json") == 0
    listed = json.loads(capsys.readouterr().out)
    assert [entry["id"] for entry in listed] == [count_id]

    assert run(db_path, "count", "due", "--days", "90", "--json") == 0
    due = json.loads(capsys.readouterr().out)
    assert "A-01-1" not in {entry["location_code"] for entry in due}

    assert (
        run(
            db_path,
            "count",
            "accuracy",
            "--from",
            "2020-01-01",
            "--to",
            "2030-01-01",
            "--json",
        )
        == 0
    )
    stats = json.loads(capsys.readouterr().out)
    assert stats["lines_counted"] == 2
    assert stats["exact_lines"] == 1


def test_count_errors_exit_cleanly(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "count", "start", "ZZ-99") == 3  # NotFound
    assert "error:" in capsys.readouterr().err
    assert run(db_path, "count", "show", "999") == 3
    capsys.readouterr()
    assert run(db_path, "count", "start", "A-01-1", "--json") == 0
    count_id = json.loads(capsys.readouterr().out)["id"]
    # Completing with uncounted lines is a state error, not a traceback.
    assert run(db_path, "count", "complete", str(count_id)) == 5
    assert "uncounted" in capsys.readouterr().err
    assert run(db_path, "count", "cancel", str(count_id), "--note", "redo") == 0
    assert "cancelled" in capsys.readouterr().out


def test_damage_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "damage",
            "report",
            "--lot",
            "LOT-9",
            "--location",
            "A-01-1",
            "--qty",
            "3",
            "--reason",
            "crushed cases",
            "--json",
        )
        == 0
    )
    event = json.loads(capsys.readouterr().out)
    assert event["quarantine_location_code"] == "Q-01"
    assert event["status"] == "open"

    assert run(db_path, "damage", "list", "--status", "open", "--json") == 0
    listed = json.loads(capsys.readouterr().out)
    assert [entry["id"] for entry in listed] == [event["id"]]

    assert run(db_path, "damage", "quarantine", "--json") == 0
    quarantined = json.loads(capsys.readouterr().out)
    assert quarantined[0]["qty_units"] == 3

    assert run(db_path, "damage", "summary") == 0
    summary_out = capsys.readouterr().out
    assert "crushed cases" in summary_out
    assert "by customer" in summary_out

    assert (
        run(
            db_path,
            "damage",
            "resolve",
            str(event["id"]),
            "--note",
            "written off",
        )
        == 0
    )
    assert "resolved" in capsys.readouterr().out
    assert run(db_path, "damage", "show", str(event["id"]), "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["resolution_note"] == "written off"


def test_expiry_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    conn = db_module.connect(db_path)
    add_lot(conn, lot_id=6, product_id=1, lot_code="OLD-PEAS", expiry="2026-12-20")
    add_stock(conn, lot_id=6, location_id=1, qty=8, reserved=2)
    add_lot(conn, lot_id=7, product_id=1, lot_code="SOON", expiry="2027-01-05")
    add_stock(conn, lot_id=7, location_id=2, qty=5)
    conn.close()

    assert (
        run(
            db_path,
            "expiry",
            "near",
            "--days",
            "30",
            "--as-of",
            "2026-12-26",
            "--json",
        )
        == 0
    )
    near = json.loads(capsys.readouterr().out)
    assert [entry["lot_code"] for entry in near] == ["SOON"]

    assert run(db_path, "expiry", "sweep", "--as-of", "2026-12-26") == 0
    sweep_out = capsys.readouterr().out
    assert "OLD-PEAS" in sweep_out
    assert "RED FLAGS" in sweep_out

    assert run(db_path, "expiry", "stock", "--json") == 0
    expired = json.loads(capsys.readouterr().out)
    assert {entry["location_code"] for entry in expired} == {"A-01-1", "Q-01"}

    # Disposal without --yes refuses.
    assert run(db_path, "expiry", "dispose-expired") == 2
    assert "confirm" in capsys.readouterr().err
    assert run(db_path, "expiry", "dispose-expired", "--yes", "--json") == 0
    disposed = json.loads(capsys.readouterr().out)
    assert disposed["units_disposed"] == 6
    assert len(disposed["reserved_red_flags"]) == 1


def test_expiry_release_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    conn: sqlite3.Connection = db_module.connect(db_path)
    conn.execute("UPDATE locations SET capacity_units = 100 WHERE code = 'Q-01'")
    conn.commit()
    conn.close()
    assert (
        run(
            db_path,
            "damage",
            "report",
            "--lot",
            "LOT-3",
            "--location",
            "A-01-1",
            "--qty",
            "25",
            "--reason",
            "audit hold",
            "--json",
        )
        == 0
    )
    event = json.loads(capsys.readouterr().out)
    # Release is blocked while the damage event is open.
    assert (
        run(
            db_path,
            "expiry",
            "release",
            "LOT-3",
            "--reason",
            "QA cleared",
            "--to",
            "A-01-2",
        )
        == 5
    )
    capsys.readouterr()
    assert run(db_path, "damage", "resolve", str(event["id"])) == 0
    capsys.readouterr()
    assert (
        run(
            db_path,
            "expiry",
            "release",
            "ACME:CORN:LOT-3",
            "--reason",
            "QA cleared",
            "--to",
            "A-01-2",
            "--json",
        )
        == 0
    )
    released = json.loads(capsys.readouterr().out)
    assert released["lot_status"] == "available"
    assert released["moved_units"] == 25
