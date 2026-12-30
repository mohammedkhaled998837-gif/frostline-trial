"""Duplicate receiving file and late reading after newer good one."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from frostline import billing, chambers_monitoring, transfer
from frostline import db as db_module
from frostline.errors import ConflictError
from helpers import seed_chamber, seed_customer, seed_location, seed_product, seed_sensor

UTC = timezone.utc


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = db_module.connect(tmp_path / "f.db")
    chamber = seed_chamber(connection)
    seed_location(connection, chamber)
    customer = seed_customer(connection, code="HARBOUR")
    seed_product(connection, customer, sku="SALMON-5KG")
    seed_sensor(connection, chamber)
    connection.commit()
    return connection


def _stock_csv(qty: int = 450) -> str:
    header = "customer_code,sku,lot_code,location_code,qty_units,expiry_date"
    return f"{header}\nHARBOUR,SALMON-5KG,LOT-1,A-01-1,{qty},2027-06-30\n"


def test_same_receiving_file_twice_rejected_stock_unchanged(conn: sqlite3.Connection) -> None:
    first = transfer.import_csv(
        conn,
        "stock",
        _stock_csv(),
        actor="sam",
        entry_kind="receiving",
        authorization_number="AUTH-1",
    )
    assert first["applied"] and first["created"] == 1
    with pytest.raises(ConflictError, match="AUTH-1"):
        transfer.import_csv(
            conn,
            "stock",
            _stock_csv(),
            actor="sam",
            skip_errors=True,
            entry_kind="receiving",
            authorization_number="AUTH-1",
        )
    total = conn.execute("SELECT COALESCE(SUM(qty_units),0) FROM stock").fetchone()[0]
    assert total == 450


def test_opening_balance_no_receiving_fee(conn: sqlite3.Connection) -> None:
    result = transfer.import_csv(
        conn,
        "stock",
        _stock_csv(qty=100),
        actor="sam",
        entry_kind="opening",
        authorization_number="OPEN-1",
    )
    assert result["applied"]
    today = datetime.now(UTC).date().isoformat()
    quantities = billing.handling_quantities(
        conn, customer_code="HARBOUR", period_start=today, period_end=today
    )
    assert quantities["receiving_units"] == 0


def test_late_bad_reading_after_newer_good_opens_alert(conn: sqlite3.Connection) -> None:
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    good_at = base - timedelta(hours=1)
    late_at = base - timedelta(hours=3, minutes=30)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    chambers_monitoring.record_reading(
        conn, sensor_code="S1", temp_milli=-20_000, recorded_at=good_at.strftime(fmt)
    )
    result = chambers_monitoring.record_reading(
        conn, sensor_code="S1", temp_milli=9_500, recorded_at=late_at.strftime(fmt)
    )
    assert result["excursion_action"] == "opened"
    rows = conn.execute("SELECT status, started_at, peak_milli FROM excursions").fetchall()
    assert len(rows) == 1
    assert rows[0][1] == late_at.strftime(fmt)
    assert rows[0][2] == 9_500
