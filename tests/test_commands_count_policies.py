"""CLI tests for the count-policies command group."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cli_helpers import run, run_json
from counts_helpers import add_lot, add_stock, seed_warehouse
from frostline import db as db_module
from frostline.count_policies_schema import apply_count_policies_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn: sqlite3.Connection = db_module.connect(path)
    apply_count_policies_schema(conn)
    seed_warehouse(conn)
    add_lot(conn, lot_id=1, product_id=1, lot_code="LOT-9")
    add_stock(conn, lot_id=1, location_id=1, qty=40)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, to_location_id, qty_units, "
        "created_at) VALUES ('receive', 1, 1, 600, '2026-12-01T08:00:00Z')"
    )
    conn.execute(
        "INSERT INTO counts (location_id, status, started_at, completed_at, "
        "counted_by) VALUES (1, 'completed', '2026-11-01T09:00:00Z', "
        "'2026-11-01T09:00:00Z', 'sam')"
    )
    conn.execute(
        "INSERT INTO count_lines (count_id, lot_id, expected_qty, counted_qty) "
        "VALUES (1, 1, 100, 98)"
    )
    conn.commit()
    conn.close()
    return str(path)


def test_count_policies_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    policy = run_json(
        db_path,
        capsys,
        "count-policies",
        "create",
        "STD",
        "--name",
        "Standard programme",
        "--a-min-units",
        "500",
        "--b-min-units",
        "100",
        "--a-days",
        "30",
        "--b-days",
        "90",
        "--c-days",
        "180",
        "--tolerance-bps",
        "200",
    )
    assert policy["status"] == "draft"  # type: ignore[index]

    amended = run_json(db_path, capsys, "count-policies", "amend", "STD", "--count-minutes", "45")
    assert amended["count_minutes"] == 45  # type: ignore[index]

    active = run_json(db_path, capsys, "count-policies", "activate", "STD")
    assert active["status"] == "active"  # type: ignore[index]

    locations = run_json(
        db_path, capsys, "count-policies", "classify-locations", "--as-of", "2026-12-26"
    )
    by_code = {item["location_code"]: item for item in locations["locations"]}  # type: ignore[index]
    assert by_code["A-01-1"]["abc_class"] == "A"
    assert by_code["A-01-1"]["due_date"] == "2026-12-01"

    products = run_json(
        db_path, capsys, "count-policies", "classify-products", "--as-of", "2026-12-26"
    )
    assert products["summary"]["a_class"] == 1  # type: ignore[index]

    due = run_json(db_path, capsys, "count-policies", "due", "--as-of", "2026-12-26")
    assert "A-01-1" in [item["location_code"] for item in due]  # type: ignore[union-attr]

    generated = run_json(db_path, capsys, "count-policies", "generate", "--as-of", "2026-12-26")
    assert generated["summary"]["created"] == 4  # type: ignore[index]

    tasks = run_json(db_path, capsys, "count-policies", "tasks", "--as-of", "2026-12-26")
    assert tasks["labour_available"] is True  # type: ignore[index]
    assert tasks["summary"]["tasks_created"] == 4  # type: ignore[index]

    schedule = run_json(db_path, capsys, "count-policies", "schedule", "--status", "task_created")
    assert len(schedule) == 4  # type: ignore[arg-type]

    variance = run_json(
        db_path,
        capsys,
        "count-policies",
        "report",
        "variance",
        "--from",
        "2026-11-01",
        "--to",
        "2026-12-26",
    )
    assert variance["overall"]["shrinkage_units"] == 2  # type: ignore[index]
    assert variance["overall"]["within_tolerance_lines"] == 1  # type: ignore[index]

    compliance = run_json(
        db_path,
        capsys,
        "count-policies",
        "report",
        "compliance",
        "--as-of",
        "2026-12-26",
    )
    assert compliance["due"] == 4  # type: ignore[index]
    assert compliance["task_created_items"] == 4  # type: ignore[index]

    # Human-readable output also works for the main leaves.
    assert run(db_path, "count-policies", "list") == 0
    assert "STD" in capsys.readouterr().out
    assert run(db_path, "count-policies", "show", "STD") == 0
    capsys.readouterr()

    retired = run_json(db_path, capsys, "count-policies", "retire", "STD")
    assert retired["status"] == "retired"  # type: ignore[index]
    assert retired["cancelled_items"] == 4  # type: ignore[index]
