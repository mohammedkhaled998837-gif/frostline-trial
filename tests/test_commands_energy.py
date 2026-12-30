"""CLI tests for the energy command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run, run_json
from frostline import db as db_module
from frostline.energy_schema import apply_energy_schema
from helpers import seed_chamber, seed_customer, seed_location, seed_lot, seed_product


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_energy_schema(conn)
    chamber_id = seed_chamber(conn, "FZ-01")
    location_id = seed_location(conn, chamber_id, "FZ-01-A1")
    customer_id = seed_customer(conn, "ACME")
    product_id = seed_product(conn, customer_id, "ACME-SKU")
    lot_id = seed_lot(conn, product_id, "ACME-LOT")
    conn.execute(
        "INSERT INTO movements (kind, lot_id, from_location_id, to_location_id, "
        "qty_units, reference, actor, note, created_at) "
        "VALUES ('receive', ?, NULL, ?, 10, '', 'operator', '', '2026-11-30T08:00:00Z')",
        (lot_id, location_id),
    )
    conn.commit()
    conn.close()
    return str(path)


def test_energy_flow_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    meter = run_json(
        db_path,
        capsys,
        "energy",
        "meter",
        "add",
        "FZ1-METER",
        "Freezer 1 meter",
        "--chamber",
        "FZ-01",
        "--serial",
        "SN-88",
    )
    assert meter["code"] == "FZ1-METER"  # type: ignore[index]
    assert meter["scope"] == "chamber"  # type: ignore[index]

    reading = run_json(
        db_path,
        capsys,
        "energy",
        "reading",
        "add",
        "FZ1-METER",
        "--kwh",
        "1000.000",
        "--at",
        "2026-12-01T00:00:00Z",
    )
    assert reading["cumulative_milli_kwh"] == 1_000_000  # type: ignore[index]
    run_json(
        db_path,
        capsys,
        "energy",
        "reading",
        "add",
        "FZ1-METER",
        "--milli-kwh",
        "1100000",
        "--at",
        "2026-12-11T00:00:00Z",
    )

    tariff = run_json(
        db_path,
        capsys,
        "energy",
        "tariff",
        "add",
        "STD",
        "Standard",
        "--cents-per-kwh",
        "10",
        "--from",
        "2026-01-01",
    )
    assert tariff["cents_per_kwh"] == 10  # type: ignore[index]

    consumption = run_json(
        db_path,
        capsys,
        "energy",
        "consumption",
        "FZ1-METER",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-10",
    )
    assert consumption["consumption_kwh"] == "100"  # type: ignore[index]
    assert consumption["complete"] is True  # type: ignore[index]

    allocation = run_json(
        db_path,
        capsys,
        "energy",
        "allocate",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-10",
    )
    assert allocation["total_cost_cents"] == 1000  # type: ignore[index]
    assert allocation["customers"] == [  # type: ignore[index]
        {"customer_code": "ACME", "unit_days": 100, "allocated_cents": 1000}
    ]

    efficiency = run_json(
        db_path,
        capsys,
        "energy",
        "efficiency",
        "--from",
        "2026-12-01",
        "--to",
        "2026-12-10",
    )
    assert efficiency["chambers"][0]["milli_kwh_per_unit_day"] == 1000  # type: ignore[index]

    meters = run_json(db_path, capsys, "energy", "meter", "list")
    assert [row["code"] for row in meters] == ["FZ1-METER"]  # type: ignore[union-attr]
    readings = run_json(db_path, capsys, "energy", "reading", "list", "FZ1-METER")
    assert [row["cumulative_kwh"] for row in readings] == ["1100", "1000"]  # type: ignore[union-attr]
    tariffs = run_json(db_path, capsys, "energy", "tariff", "list")
    assert [row["code"] for row in tariffs] == ["STD"]  # type: ignore[union-attr]


def test_energy_human_output(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db_path,
            "energy",
            "meter",
            "add",
            "FZ1-METER",
            "Freezer 1 meter",
            "--chamber",
            "FZ-01",
        )
        == 0
    )
    assert "FZ1-METER" in capsys.readouterr().out
    assert run(db_path, "energy", "meter", "list") == 0
    out = capsys.readouterr().out
    assert "FZ1-METER" in out
    assert "chamber" in out


def test_energy_cli_errors(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    # Unknown meter: not-found exit code 3.
    assert run(db_path, "energy", "meter", "show", "NOPE") == 3
    assert "not found" in capsys.readouterr().err
    # Neither scope: validation exit code 2.
    assert run(db_path, "energy", "meter", "add", "M-1", "Orphan") == 2
    capsys.readouterr()
    assert (
        run(
            db_path,
            "energy",
            "meter",
            "add",
            "FZ1-METER",
            "Freezer 1",
            "--chamber",
            "FZ-01",
        )
        == 0
    )
    capsys.readouterr()
    # Both reading units at once: validation exit code 2.
    assert (
        run(
            db_path,
            "energy",
            "reading",
            "add",
            "FZ1-METER",
            "--kwh",
            "1",
            "--milli-kwh",
            "1000",
        )
        == 2
    )
    capsys.readouterr()
    assert (
        run(
            db_path,
            "energy",
            "reading",
            "add",
            "FZ1-METER",
            "--kwh",
            "100",
            "--at",
            "2026-12-01T00:00:00Z",
        )
        == 0
    )
    capsys.readouterr()
    # Dial going backwards without a reset kind: validation exit code 2.
    assert (
        run(
            db_path,
            "energy",
            "reading",
            "add",
            "FZ1-METER",
            "--kwh",
            "90",
            "--at",
            "2026-12-02T00:00:00Z",
        )
        == 2
    )
    assert "below the previous" in capsys.readouterr().err
    # Allocation with no tariff effective: state exit code 5.
    assert run(db_path, "energy", "allocate", "--from", "2026-12-01", "--to", "2026-12-10") == 5
    capsys.readouterr()


def test_energy_missing_schema_is_typed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "plain.db"
    conn = db_module.connect(path)
    # Migration 6 will create the tables; drop them to simulate an older DB.
    for table in ("energy_meter_readings", "energy_tariffs", "energy_meters"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    conn.close()
    # DatabaseError exit code 8, not a raw sqlite traceback.
    assert run(str(path), "energy", "meter", "list") == 8
    assert "energy tables are missing" in capsys.readouterr().err
