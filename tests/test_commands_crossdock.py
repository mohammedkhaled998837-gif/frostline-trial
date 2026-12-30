"""CLI tests for the crossdock command group."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import db as db_module
from frostline.crossdock_schema import apply_crossdock_schema
from frostline.timeutil import today_utc

EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
# Flow events are stamped at fixed clock times, so anchor them to
# yesterday: today at 08:00Z is still in the future when the suite
# runs in the morning, and future stamps are refused.
FLOW_DAY = (today_utc() - timedelta(days=1)).isoformat()


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_crossdock_schema(conn)
    conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, created_at) VALUES ('FZ1', 'Freezer 1', 'freezer', "
        "-25000, -18000, -21000, '2026-01-01T00:00:00Z')"
    )
    chamber_id = conn.execute("SELECT id FROM chambers").fetchone()["id"]
    for code, kind, capacity in (
        ("FZ-A01", "pallet", 100),
        ("FZ-Q01", "quarantine", 50),
        ("XD-LANE-1", "dock", 50),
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


def seed_flow(db_path: str, capsys: pytest.CaptureFixture[str]) -> str:
    lane = run_json(
        db_path, capsys, "crossdock", "lane", "add", "XD-LANE-1", "--sla-minutes", "180"
    )
    assert lane["dwell_sla_minutes"] == 180  # type: ignore[index]
    run_json(
        db_path,
        capsys,
        "order",
        "create",
        "ORD-1",
        "--customer",
        "ACME",
        "--line",
        "PEAS:30",
    )
    receipt = run_json(
        db_path,
        capsys,
        "receipt",
        "create",
        "RCV-1",
        "--customer",
        "ACME",
        "--line",
        f"PEAS:LOT-1:40:{EXPIRY}",
    )
    line_id = receipt["lines"][0]["id"]  # type: ignore[index]
    run_json(db_path, capsys, "receipt", "arrive", "RCV-1")
    run_json(db_path, capsys, "receipt", "start", "RCV-1")
    flow = run_json(
        db_path,
        capsys,
        "crossdock",
        "plan",
        "RCV-1",
        str(line_id),
        "XD-LANE-1",
        "--order",
        "ORD-1",
    )
    return str(flow["number"])  # type: ignore[index]


def test_crossdock_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    number = seed_flow(db_path, capsys)
    staged = run_json(
        db_path,
        capsys,
        "crossdock",
        "stage",
        number,
        "--qty",
        "40",
        "--at",
        f"{FLOW_DAY}T08:00:00Z",
    )
    assert staged["status"] == "staged"  # type: ignore[index]
    allocated = run_json(db_path, capsys, "crossdock", "allocate", number)
    assert allocated["allocated_now"] == 30  # type: ignore[index]
    dispatched = run_json(
        db_path, capsys, "crossdock", "dispatch", number, "--at", f"{FLOW_DAY}T09:00:00Z"
    )
    assert dispatched["dispatched_now"] == 30  # type: ignore[index]
    diverted = run_json(db_path, capsys, "crossdock", "divert", number, "FZ-A01")
    assert diverted["status"] == "dispatched"  # type: ignore[index]

    shown = run_json(db_path, capsys, "crossdock", "show", number)
    assert shown["allocations"][0]["allocation_status"] == "picked"  # type: ignore[index]
    listing = run_json(db_path, capsys, "crossdock", "list", "--status", "dispatched")
    assert [row["number"] for row in listing] == [number]  # type: ignore[index]
    board = run_json(db_path, capsys, "crossdock", "report", "board")
    assert board["breaching_flows"] == 0  # type: ignore[index]
    throughput = run_json(
        db_path,
        capsys,
        "crossdock",
        "report",
        "throughput",
        "--since",
        FLOW_DAY,
        "--until",
        FLOW_DAY,
    )
    assert throughput["dispatched_units"] == 30  # type: ignore[index]
    assert throughput["sla_compliance_bp"] == 10000  # type: ignore[index]
    # Human output renders too.
    code, out, _err = run_captured(db_path, capsys, "crossdock", "lane", "list")
    assert code == 0
    assert "XD-LANE-1" in out


def test_crossdock_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "crossdock", "lane", "add", "FZ-A01")
    assert code != 0
    assert "dock locations" in err
    number = seed_flow(db_path, capsys)
    code, _out, err = run_captured(db_path, capsys, "crossdock", "dispatch", number)
    assert code != 0
    assert "cannot dispatch" in err
    code, _out, _err = run_captured(
        db_path, capsys, "crossdock", "exception", number, "short", "--note", "truck short"
    )
    assert code == 0
    code, _out, _err = run_captured(
        db_path, capsys, "crossdock", "resolve", number, "--note", "recounted"
    )
    assert code == 0
    exceptions = run_json(db_path, capsys, "crossdock", "report", "exceptions")
    assert exceptions["open_exceptions"] == 0  # type: ignore[index]
