"""CLI tests for the waves command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.waves_schema import apply_waves_schema

TS = "2026-12-01T08:00:00Z"


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_waves_schema(conn)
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
        "status, created_at) VALUES (1, 1, 'LOT-1', '2027-06-15', ?, 'available', ?)",
        (TS, TS),
    )
    conn.execute(
        "INSERT INTO stock (lot_id, location_id, qty_units, reserved_units, "
        "updated_at) VALUES (1, 1, 20, 0, ?)",
        (TS,),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_wave_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(db_path, "order", "create", "ORD-1", "--customer", "ACME", "--line", "PEAS-1KG:4") == 0
    )
    capsys.readouterr()

    wave = run_json(db_path, capsys, "waves", "create", "--zone", "freezer", "--chamber", "FZ-01")
    number = wave["number"]  # type: ignore[index]
    assert wave["status"] == "planned"  # type: ignore[index]

    added = run_json(db_path, capsys, "waves", "add", number, "ORD-1")
    assert added["orders"][0]["order_reference"] == "ORD-1"  # type: ignore[index]

    released = run_json(db_path, capsys, "waves", "release", number)
    assert released["status"] == "released"  # type: ignore[index]
    assert released["release_outcomes"][0]["outcome"] == "reserved"  # type: ignore[index]

    listing = run_json(db_path, capsys, "waves", "pick-list", number)
    assert listing["stop_count"] == 1  # type: ignore[index]
    allocation_id = listing["stops"][0]["lines"][0]["allocation_id"]  # type: ignore[index]

    picked = run_json(db_path, capsys, "waves", "pick", number, str(allocation_id))
    assert picked["status"] == "completed"  # type: ignore[index]

    progress = run_json(db_path, capsys, "waves", "report", "progress")
    assert progress["open_waves"] == 0  # type: ignore[index]

    listed = run_json(db_path, capsys, "waves", "list", "--status", "completed")
    assert listed[0]["number"] == number  # type: ignore[index]


def test_wave_cli_human_output_and_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db_path, "waves", "create") == 0
    out = capsys.readouterr().out
    assert "WAVE-" in out
    # Unknown wave is a typed CLI failure, not a traceback.
    assert run(db_path, "waves", "show", "WAVE-2026-9999") != 0
    capsys.readouterr()
