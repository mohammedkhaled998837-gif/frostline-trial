"""CLI tests for the plan group, driven through frostline.cli.main."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from tests.test_planning import (
    add_chamber,
    add_customer,
    add_location,
    add_order,
    add_picks,
    add_product,
    add_receipt,
    add_stock,
)

from cli_helpers import run, run_json
from frostline import db as db_module

DOCK_ARGS = (
    "--doors",
    "D1,D2",
    "--inbound-minutes",
    "60",
    "--outbound-minutes",
    "45",
    "--day-start",
    "06:00",
    "--day-end",
    "18:00",
)
TASK_ARGS = (
    "--count-due-days",
    "30",
    "--expiry-within-days",
    "14",
    "--excursion-minutes",
    "20",
    "--receipt-minutes",
    "45",
    "--order-pick-minutes",
    "30",
    "--order-ship-minutes",
    "15",
    "--count-minutes",
    "25",
    "--expiry-sweep-minutes",
    "30",
    "--near-expiry-minutes",
    "15",
    "--invoice-overdue-minutes",
    "10",
)


@pytest.fixture()
def seeded_db(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    chamber = add_chamber(conn)
    customer = add_customer(conn)
    peas = add_product(conn, customer, "PEAS")
    face = add_location(conn, chamber, "S-01", kind="shelf", capacity=100)
    pallet = add_location(conn, chamber, "P-01", aisle="F", capacity=500)
    prime = add_location(conn, chamber, "A-02-1", kind="shelf", rack="02", capacity=100)
    assert prime
    lot_face = add_stock(conn, peas, face, 10, lot_code="FACE")
    add_stock(conn, peas, pallet, 90, lot_code="RESERVE")
    add_picks(conn, lot_face, 280)
    add_receipt(
        conn,
        customer,
        "RCV-1",
        expected_at="2026-12-27T08:00:00Z",
        product_id=peas,
        expected_qty=20,
    )
    add_order(conn, customer, "ORD-1", ship_at="2026-12-27T09:00:00Z")
    conn.commit()
    conn.close()
    return str(path)


def test_plan_replenishment_json(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    plan = run_json(
        seeded_db,
        capsys,
        "plan",
        "replenishment",
        "--threshold",
        "25",
        "--window-days",
        "28",
        "--as-of",
        "2026-12-26",
    )
    assert plan["threshold_percent"] == 25
    assert plan["window_days"] == 28
    assert plan["summary"]["pick_faces_low"] == 1
    assert plan["suggestions"][0]["suggested_units"] == 90


def test_plan_replenishment_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(
        seeded_db,
        "plan",
        "replenishment",
        "--threshold",
        "25",
        "--window-days",
        "28",
        "--as-of",
        "2026-12-26",
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "S-01" in out
    assert "low pick faces" in out


def test_plan_slotting_json(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    analysis = run_json(
        seeded_db,
        capsys,
        "plan",
        "slotting",
        "--window-days",
        "90",
        "--prime-aisles",
        "2",
        "--as-of",
        "2026-12-26",
    )
    assert analysis["window_days"] == 90
    assert analysis["prime_aisles"] == 2
    assert analysis["products"][0]["velocity_class"] == "A"
    assert analysis["summary"]["products_classified"] == 1


def test_plan_policy_flags_have_no_defaults(
    seeded_db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Threshold/window and velocity window/prime aisles are
    # operator/site planning policy, so omitting any is refused.
    with pytest.raises(SystemExit) as replenishment_exit:
        run(seeded_db, "plan", "replenishment", "--as-of", "2026-12-26")
    assert replenishment_exit.value.code == 2
    assert "--threshold" in capsys.readouterr().err
    with pytest.raises(SystemExit) as slotting_exit:
        run(seeded_db, "plan", "slotting", "--as-of", "2026-12-26")
    assert slotting_exit.value.code == 2
    assert "--window-days" in capsys.readouterr().err


def test_plan_dock_json_and_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    schedule = run_json(seeded_db, capsys, "plan", "dock", "--day", "2026-12-27", *DOCK_ARGS)
    assert schedule["summary"]["assigned"] == 2
    assert run(seeded_db, "plan", "dock", "--day", "2026-12-27", *DOCK_ARGS) == 0
    assert "RCV-1" in capsys.readouterr().out


def test_plan_tasks_json_and_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    queue = run_json(
        seeded_db, capsys, "plan", "tasks", "--as-of", "2026-12-26T08:00:00Z", *TASK_ARGS
    )
    assert queue["summary"]["tasks"] >= 1
    assert run(seeded_db, "plan", "tasks", "--as-of", "2026-12-26T08:00:00Z", *TASK_ARGS) == 0
    assert "tasks" in capsys.readouterr().out


def test_plan_capacity_json_and_human(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    forecast = run_json(
        seeded_db, capsys, "plan", "capacity", "--days", "3", "--as-of", "2026-12-26"
    )
    assert forecast["chambers"][0]["chamber_code"] == "FZ-01"
    assert len(forecast["chambers"][0]["daily"]) == 3
    assert run(seeded_db, "plan", "capacity", "--days", "3", "--as-of", "2026-12-26") == 0
    assert "FZ-01" in capsys.readouterr().out


def test_plan_invalid_input_exit_code(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(seeded_db, "plan", "capacity", "--days", "3", "--chamber", "NOPE")
    assert code == 2  # ValidationError
    assert "chamber not found" in capsys.readouterr().err


def test_plan_actor_flag_accepted(seeded_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            seeded_db,
            "plan",
            "tasks",
            "--actor",
            "sam",
            "--as-of",
            "2026-12-26T08:00:00Z",
            *TASK_ARGS,
            "--json",
        )
        == 0
    )
    json.loads(capsys.readouterr().out)


def test_seeded_db_is_real_sqlite(seeded_db: str) -> None:
    conn = sqlite3.connect(seeded_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM chambers").fetchone()[0] == 1
    finally:
        conn.close()
