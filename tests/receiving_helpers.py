"""Shared seeding and helpers for the receiving test modules."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from frostline import receiving
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import today_utc
from helpers import seed_chamber, seed_customer, seed_location, seed_product

FUTURE_EXPIRY = (today_utc() + timedelta(days=180)).isoformat()
PAST_EXPIRY = (today_utc() - timedelta(days=1)).isoformat()
TODAY = today_utc().isoformat()
YESTERDAY = (today_utc() - timedelta(days=1)).isoformat()
TOMORROW = (today_utc() + timedelta(days=1)).isoformat()


def seed(conn: sqlite3.Connection) -> None:
    chambers = [
        ("FZ1", "Freezer 1", "freezer", -25000, -18000, -21000, "active"),
        ("BL1", "Blast 1", "blast", -40000, -30000, -35000, "active"),
        ("CH1", "Chiller 1", "chiller", 0, 5000, 2000, "active"),
        ("AM1", "Ambient 1", "ambient", 15000, 25000, 20000, "active"),
        ("FZ2", "Freezer 2", "freezer", -25000, -18000, -21000, "maintenance"),
    ]
    chamber_ids: dict[str, int] = {}
    for code, name, kind, low, high, target, status in chambers:
        chamber_ids[code] = seed_chamber(
            conn,
            code,
            name=name,
            kind=kind,
            temp_min_milli=low,
            temp_max_milli=high,
            target_milli=target,
            status=status,
            now="2026-01-01T00:00:00Z",
        )
    locations = [
        ("FZ-A01", "FZ1", "pallet", 100, "active"),
        ("FZ-A02", "FZ1", "pallet", 10, "active"),
        ("FZ-BULK", "FZ1", "bulk", 0, "active"),
        ("FZ-Q01", "FZ1", "quarantine", 50, "active"),
        ("FZ-DOCK", "FZ1", "dock", 0, "active"),
        ("FZ-BLK", "FZ1", "pallet", 100, "blocked"),
        ("BL-A01", "BL1", "pallet", 100, "active"),
        ("CH-A01", "CH1", "pallet", 100, "active"),
        ("CH-Q01", "CH1", "quarantine", 20, "active"),
        ("AM-A01", "AM1", "pallet", 100, "active"),
        ("FZ2-A01", "FZ2", "pallet", 100, "active"),
    ]
    for code, chamber, kind, capacity, status in locations:
        seed_location(
            conn,
            chamber_ids[chamber],
            code,
            kind=kind,
            capacity_units=capacity,
            status=status,
            now="2026-01-01T00:00:00Z",
        )
    customers = [
        ("ACME", "Acme Foods", "active"),
        ("BETA", "Beta Frozen", "active"),
        ("SUSP", "Suspended Co", "suspended"),
        ("CLOSED", "Closed Co", "closed"),
    ]
    customer_ids: dict[str, int] = {}
    for code, name, status in customers:
        customer_ids[code] = seed_customer(
            conn, code, name=name, status=status, now="2026-01-01T00:00:00Z"
        )
    products = [
        ("ACME", "PEAS", "Frozen peas", "frozen", "active"),
        ("ACME", "MILK", "Chilled milk", "chilled", "active"),
        ("ACME", "RICE", "Ambient rice", "ambient", "active"),
        ("ACME", "OLD", "Discontinued line", "frozen", "discontinued"),
        ("BETA", "PEAS", "Beta peas", "frozen", "active"),
        ("BETA", "ONLYBETA", "Beta only", "frozen", "active"),
    ]
    for customer, sku, name, temp_class, status in products:
        seed_product(
            conn,
            customer_ids[customer],
            sku,
            name=name,
            temp_class=temp_class,
            status=status,
            now="2026-01-01T00:00:00Z",
        )


@pytest.fixture()
def wh(conn: sqlite3.Connection) -> sqlite3.Connection:
    seed(conn)
    return conn


def peas_line(qty: int = 40, lot: str = "L100", expiry: str = FUTURE_EXPIRY) -> ReceiptLineInput:
    return ReceiptLineInput(sku="PEAS", lot_code=lot, expected_qty=qty, expiry_date=expiry)


def book(
    wh: sqlite3.Connection,
    reference: str = "RCV-1",
    lines: tuple[ReceiptLineInput, ...] = (peas_line(),),
    **kwargs: object,
) -> dict[str, object]:
    return receiving.create_receipt(
        wh,
        reference=reference,
        customer_code="ACME",
        lines=lines,
        **kwargs,  # type: ignore[arg-type]
    )


def open_receipt(wh: sqlite3.Connection, reference: str = "RCV-1") -> dict[str, object]:
    book(wh, reference)
    receiving.arrive_receipt(wh, reference=reference, dock_door="D3")
    return receiving.start_receiving(wh, reference=reference)


def first_line_id(summary: dict[str, object]) -> int:
    lines = summary["lines"]
    assert isinstance(lines, list)
    return int(lines[0]["id"])


def stock_qty(wh: sqlite3.Connection, lot_code: str, location_code: str) -> int:
    row = wh.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS qty FROM stock s "
        "JOIN lots l ON l.id = s.lot_id JOIN locations loc ON loc.id = s.location_id "
        "WHERE l.lot_code = ? AND loc.code = ?",
        (lot_code, location_code),
    ).fetchone()
    return int(row["qty"])
