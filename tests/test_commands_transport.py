"""CLI tests for the transport command group."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.timeutil import today_utc
from frostline.transport_schema import apply_transport_schema

DAY = (today_utc() - timedelta(days=1)).isoformat()


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_transport_schema(conn)
    conn.execute(
        "INSERT INTO customers (code, name, created_at) "
        "VALUES ('ACME', 'Acme Foods', '2026-01-01T00:00:00Z')"
    )
    customer_id = conn.execute("SELECT id FROM customers").fetchone()["id"]
    conn.execute(
        "INSERT INTO products (customer_id, sku, name, temp_class, created_at) "
        "VALUES (?, 'PEAS', 'Frozen peas', 'frozen', '2026-01-01T00:00:00Z')",
        (customer_id,),
    )
    product_id = conn.execute("SELECT id FROM products").fetchone()["id"]
    conn.execute(
        "INSERT INTO orders (customer_id, reference, status, created_at) "
        "VALUES (?, 'ORD-1', 'confirmed', '2026-01-01T00:00:00Z')",
        (customer_id,),
    )
    order_id = conn.execute("SELECT id FROM orders").fetchone()["id"]
    conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered) VALUES (?, ?, 40)",
        (order_id, product_id),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_transport_cli_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    route = run_json(
        db_path,
        capsys,
        "transport",
        "route",
        "create",
        "--date",
        DAY,
        "--plate",
        "TRL-441",
        "--driver",
        "Sam Reyes",
        "--temp-min",
        "-25",
        "--temp-max",
        "-18",
    )
    number = route["number"]
    assert route["status"] == "planned"
    assert route["temp_min_milli"] == -25000

    route = run_json(
        db_path,
        capsys,
        "transport",
        "stop",
        "add",
        number,
        "ORD-1",
        "--planned-at",
        f"{DAY}T09:00:00Z",
    )
    assert route["stops"][0]["expected_qty"] == 40

    run_json(db_path, capsys, "transport", "depart", number, "--at", f"{DAY}T08:00:00Z")
    temp = run_json(
        db_path,
        capsys,
        "transport",
        "temp-check",
        number,
        "--temp",
        "-15.5",
        "--at",
        f"{DAY}T08:30:00Z",
    )
    assert temp["excursion_count"] == 1

    run_json(
        db_path,
        capsys,
        "transport",
        "arrive",
        number,
        "1",
        "--at",
        f"{DAY}T09:05:00Z",
    )
    route = run_json(
        db_path,
        capsys,
        "transport",
        "pod",
        number,
        "1",
        "--received",
        "40",
        "--signature",
        "Jo Lee",
        "--at",
        f"{DAY}T09:15:00Z",
    )
    assert route["stops"][0]["status"] == "delivered"

    route = run_json(
        db_path,
        capsys,
        "transport",
        "complete",
        number,
        "--at",
        f"{DAY}T10:00:00Z",
        "--fuel-cents",
        "8500",
        "--driver-cents",
        "22000",
    )
    assert route["status"] == "completed"
    assert route["total_cost_cents"] == 30500

    cost = run_json(
        db_path,
        capsys,
        "transport",
        "report",
        "cost",
        "--since",
        DAY,
        "--until",
        DAY,
    )
    assert cost["cost_per_stop_cents"] == 30500
    on_time = run_json(db_path, capsys, "transport", "report", "on-time")
    assert on_time["on_time_stops"] == 1

    code, out, _err = run_captured(db_path, capsys, "transport", "route", "list")
    assert code == 0
    assert number in out


def test_transport_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "transport", "route", "show", "RTE-2026-9999")
    assert code != 0
    assert "RTE-2026-9999" in err
