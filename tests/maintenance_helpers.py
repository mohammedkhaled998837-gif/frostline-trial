"""Shared fixture and builders for the maintenance service tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import maintenance, sites
from frostline.maintenance_schema import apply_maintenance_schema
from helpers import seed_chamber


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_maintenance_schema(conn)
    seed_chamber(conn, "FZ-01")
    seed_chamber(
        conn, "CH-01", kind="chiller", temp_min_milli=0, temp_max_milli=5000, target_milli=2000
    )
    sites.create_site(conn, code="NORTH", name="North cold store")
    yield conn


def make_equipment(conn: sqlite3.Connection, code: str = "COMP-1", **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "name": "Main compressor",
        "kind": "compressor",
        "chamber_code": "FZ-01",
        "site_code": "NORTH",
    }
    defaults.update(kwargs)
    return maintenance.create_equipment(conn, code=code, **defaults)  # type: ignore[arg-type]


def seed_sensor(
    conn: sqlite3.Connection,
    code: str = "SENS-1",
    *,
    status: str = "active",
    last_calibrated_at: str = "",
    calibration_due_at: str = "",
) -> int:
    chamber_id = conn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()["id"]
    cursor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, name, installed_at, last_calibrated_at, "
        "calibration_due_at, status, created_at) VALUES (?, ?, '', '', ?, ?, ?, "
        "'2026-12-01T00:00:00Z')",
        (chamber_id, code, last_calibrated_at, calibration_due_at, status),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)
