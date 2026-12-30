"""Screen extras: orders-file import and temperature proof handlers.

Direct handler calls against a real temporary database, the same
calls the parent routing makes for ``/orders/import`` and
``/temperature-proof``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui_orders_import, webui_temp_proof
from frostline.errors import FrostlineError, ValidationError
from helpers import (
    seed_chamber,
    seed_customer,
    seed_excursion,
    seed_location,
    seed_product,
    seed_reading,
    seed_sensor,
)

FAULTY_ORDERS = (
    "reference,customer_code,sku,qty,requested_ship_at,carrier,note\n"
    "ORD-1,ACME,SKU-1,10,2026-12-29T14:00:00Z,ColdHaul,\n"
    "ORD-2,ACME,SKU-1,,29/12/2026,ColdHaul,\n"
    "ORD-1,ACME,SKU-1,5,2026-12-29T14:00:00Z,ColdHaul,\n"
)


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(connection)
    seed_location(connection, chamber)
    seed_sensor(connection, chamber)
    customer = seed_customer(connection)
    seed_product(connection, customer)
    try:
        yield connection
    finally:
        connection.close()


def _order_refs(conn: sqlite3.Connection) -> list[str]:
    return [str(row[0]) for row in conn.execute("SELECT reference FROM orders ORDER BY reference")]


def test_orders_import_check_first_creates_nothing_and_guides(conn: sqlite3.Connection) -> None:
    body = webui_orders_import.handle_orders_import(conn, {"csv_text": FAULTY_ORDERS}, actor="sam")
    assert "Check only: nothing was created" in body
    assert "ORD-2" in body and "qty must be a whole number" in body
    assert "blank quantity cell is not guessed" in body
    assert _order_refs(conn) == []


def test_orders_import_apply_creates_good_drafts_once(conn: sqlite3.Connection) -> None:
    form = {"csv_text": FAULTY_ORDERS, "apply": "1"}
    body = webui_orders_import.handle_orders_import(conn, form, actor="sam")
    # ORD-1's two rows are two lines of one order; ORD-2 is refused.
    assert "1 draft order(s) created" in body
    assert "/order?ref=ORD-1" in body
    assert _order_refs(conn) == ["ORD-1"]

    again = webui_orders_import.handle_orders_import(conn, form, actor="sam")
    assert "already exists" in again
    assert "double-book" in again
    assert _order_refs(conn) == ["ORD-1"]

    skipped = webui_orders_import.handle_orders_import(
        conn, {**form, "skip_duplicates": "1"}, actor="sam"
    )
    assert "Skipped (already recorded): ORD-1" in skipped
    assert _order_refs(conn) == ["ORD-1"]


def test_orders_import_empty_upload_refused(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="choose an orders CSV"):
        webui_orders_import.handle_orders_import(conn, {"csv_text": "  "}, actor="sam")
    page = webui_orders_import.orders_import_page()
    assert "Check / import orders file" in page
    assert "reference, customer_code, sku, qty" in page


def test_temperature_proof_shows_compliance_coverage_and_excursion(
    conn: sqlite3.Connection,
) -> None:
    sensor = int(conn.execute("SELECT id FROM sensors WHERE code = 'S1'").fetchone()[0])
    chamber = int(conn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()[0])
    seed_reading(conn, sensor, "2026-12-28T00:00:00Z", -20_000)
    seed_reading(conn, sensor, "2026-12-28T00:30:00Z", -10_000)
    seed_reading(conn, sensor, "2026-12-28T01:00:00Z", -20_000)
    seed_excursion(
        conn,
        chamber,
        sensor,
        severity="major",
        status="resolved",
        started_at="2026-12-28T00:30:00Z",
        ended_at="2026-12-28T01:00:00Z",
        peak_milli=-10_000,
    )

    body = webui_temp_proof.temp_proof_page(
        conn,
        {
            "chamber": "FZ-01",
            "since": "2026-12-28T00:00:00Z",
            "until": "2026-12-28T02:00:00Z",
            "max_gap_minutes": "60",
        },
    )
    assert "FZ-01" in body
    # 30m in band + 30m out + 60m in band (gap cap) of 120 known minutes.
    assert "Time in band" in body and "75.00%" in body
    assert "Coverage" in body and "100.00%" in body
    assert "unknown minute(s) are not" in body
    assert "major" in body and "resolved" in body
    assert "Readings in period" in body


def test_temperature_proof_defaults_and_bad_period_refused(
    conn: sqlite3.Connection,
) -> None:
    # First visit: the form asks for the site's gap policy; no report
    # is shown and no default is invented.
    body = webui_temp_proof.temp_proof_page(conn, {})
    assert "All cold rooms" in body
    assert "Longest gap between readings that still counts" in body
    assert "no usable readings" not in body
    body = webui_temp_proof.temp_proof_page(conn, {"max_gap_minutes": "60"})
    assert "All cold rooms" in body
    assert "no usable readings" in body
    with pytest.raises(FrostlineError):
        webui_temp_proof.temp_proof_page(
            conn,
            {
                "since": "2026-12-29T00:00:00Z",
                "until": "2026-12-28T00:00:00Z",
                "max_gap_minutes": "60",
            },
        )
    with pytest.raises(FrostlineError):
        webui_temp_proof.temp_proof_page(conn, {"chamber": "NOPE", "max_gap_minutes": "60"})


def test_temperature_proof_gap_policy_required_and_plain_errors(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError, match="longest gap between readings"):
        webui_temp_proof.temp_proof_page(conn, {"chamber": "FZ-01", "max_gap_minutes": ""})
    with pytest.raises(ValidationError, match="whole number of minutes"):
        webui_temp_proof.temp_proof_page(conn, {"max_gap_minutes": "an hour"})
    with pytest.raises(ValidationError, match="greater than zero"):
        webui_temp_proof.temp_proof_page(conn, {"max_gap_minutes": "0"})
