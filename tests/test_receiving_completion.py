"""Receiving tests: damaged goods, completion, cancellation, queries."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from frostline import receiving, receiving_reports
from frostline.errors import StateError, ValidationError
from frostline.receiving import ReceiptLineInput
from frostline.timeutil import today_utc
from receiving_helpers import (
    FUTURE_EXPIRY,
    TODAY,
    TOMORROW,
    YESTERDAY,
    book,
    first_line_id,
    open_receipt,
    peas_line,
    stock_qty,
    wh,
)

__all__ = ["wh"]


# --- damaged goods -----------------------------------------------------------


def test_damaged_units_quarantined_as_sibling_lot(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    result = receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=35,
        location_code="FZ-A01",
        damaged_qty=5,
        damaged_location_code="FZ-Q01",
        damage_reason="crushed cases",
        actor="sam",
    )
    assert result["damaged_lot_code"] == "L100-DMG"
    assert result["line"]["line_status"] == "fulfilled"
    assert stock_qty(wh, "L100", "FZ-A01") == 35
    assert stock_qty(wh, "L100-DMG", "FZ-Q01") == 5
    good_lot = wh.execute("SELECT status FROM lots WHERE lot_code = 'L100'").fetchone()
    damaged_lot = wh.execute(
        "SELECT status, expiry_date FROM lots WHERE lot_code = 'L100-DMG'"
    ).fetchone()
    assert good_lot["status"] == "available"
    assert damaged_lot["status"] == "quarantine"
    assert damaged_lot["expiry_date"] == FUTURE_EXPIRY
    event = wh.execute("SELECT * FROM damage_events").fetchone()
    assert event["qty_units"] == 5
    assert event["disposition"] == "quarantine"
    assert event["status"] == "open"
    assert "crushed cases" in event["reason"]
    assert event["reported_by"] == "sam"
    kinds = [row["kind"] for row in wh.execute("SELECT kind FROM movements ORDER BY id")]
    assert kinds == ["receive", "damage"]


def test_damaged_without_location_counts_only(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    result = receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=35,
        location_code="FZ-A01",
        damaged_qty=5,
    )
    assert result["damaged_lot_code"] == ""
    assert result["progress_percent"] == 100.0
    assert wh.execute("SELECT COUNT(*) AS n FROM damage_events").fetchone()["n"] == 0
    assert wh.execute("SELECT COUNT(*) AS n FROM lots").fetchone()["n"] == 1


def test_damaged_to_non_quarantine_rejected(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    with pytest.raises(ValidationError, match="quarantine location"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=first_line_id(summary),
            damaged_qty=5,
            damaged_location_code="FZ-A01",
        )
    # The whole operation rolled back: nothing counted.
    assert receiving.get_receipt(wh, reference="RCV-1")["totals"]["damaged_qty"] == 0


# --- completion and cancellation ---------------------------------------------


def test_complete_full_receipt(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=38,
        location_code="FZ-A01",
        damaged_qty=2,
        damaged_location_code="FZ-Q01",
    )
    done = receiving.complete_receipt(wh, reference="RCV-1")
    assert done["status"] == "completed"
    assert done["completed_at"]
    assert done["totals"]["received_qty"] == 38
    assert done["totals"]["damaged_qty"] == 2
    with pytest.raises(StateError, match="cancel"):
        receiving.cancel_receipt(wh, reference="RCV-1")


def test_complete_short_blocked_then_short_closed(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=30,
        location_code="FZ-A01",
    )
    with pytest.raises(StateError, match="short 10"):
        receiving.complete_receipt(wh, reference="RCV-1")
    with pytest.raises(ValidationError, match="requires a note"):
        receiving.complete_receipt(wh, reference="RCV-1", short_close=True)
    done = receiving.complete_receipt(
        wh, reference="RCV-1", short_close=True, note="carrier short-shipped"
    )
    assert done["status"] == "completed"
    assert "Short-closed: carrier short-shipped" in done["note"]
    assert done["totals"]["short_qty"] == 10


def test_complete_without_lines(wh: sqlite3.Connection) -> None:
    book(wh, lines=())
    receiving.arrive_receipt(wh, reference="RCV-1")
    receiving.start_receiving(wh, reference="RCV-1")
    with pytest.raises(StateError, match="no lines"):
        receiving.complete_receipt(wh, reference="RCV-1")


def test_cancel_before_units_land(wh: sqlite3.Connection) -> None:
    book(wh)
    cancelled = receiving.cancel_receipt(wh, reference="RCV-1", reason="truck broke down")
    assert cancelled["status"] == "cancelled"
    assert "Cancelled: truck broke down" in cancelled["note"]


def test_cancel_forbidden_after_receiving(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=1,
        location_code="FZ-A01",
    )
    with pytest.raises(StateError, match="cannot be cancelled"):
        receiving.cancel_receipt(wh, reference="RCV-1")


def test_cancel_forbidden_after_damaged_only(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    receiving.receive_line(wh, reference="RCV-1", line_id=first_line_id(summary), damaged_qty=3)
    with pytest.raises(StateError, match="cannot be cancelled"):
        receiving.cancel_receipt(wh, reference="RCV-1")


# --- queries -----------------------------------------------------------------


def test_list_receipts_filters_and_totals(wh: sqlite3.Connection) -> None:
    book(wh, "RCV-1", expected_at=TODAY)
    book(wh, "RCV-2", expected_at=TOMORROW)
    receiving.create_receipt(
        wh,
        reference="RCV-3",
        customer_code="BETA",
        expected_at=TODAY,
        lines=(ReceiptLineInput("ONLYBETA", "B1", 7, FUTURE_EXPIRY),),
    )
    receiving.arrive_receipt(wh, reference="RCV-2")
    all_rows = receiving_reports.list_receipts(wh)
    # Latest expected first; same-day ties break newest-created first.
    assert [row["reference"] for row in all_rows] == ["RCV-2", "RCV-3", "RCV-1"]
    acme = receiving_reports.list_receipts(wh, customer_code="acme")
    assert {row["reference"] for row in acme} == {"RCV-1", "RCV-2"}
    assert acme[0]["expected_qty"] == 40
    arrived = receiving_reports.list_receipts(wh, status="arrived")
    assert [row["reference"] for row in arrived] == ["RCV-2"]
    today_only = receiving_reports.list_receipts(wh, expected_from=TODAY, expected_to=TODAY)
    assert {row["reference"] for row in today_only} == {"RCV-1", "RCV-3"}
    page = receiving_reports.list_receipts(wh, limit=1, offset=1)
    assert len(page) == 1
    with pytest.raises(ValidationError, match="must be one of"):
        receiving_reports.list_receipts(wh, status="lost")
    with pytest.raises(ValidationError, match="must not be after"):
        receiving_reports.list_receipts(wh, expected_from=TOMORROW, expected_to=TODAY)


def test_dock_schedule(wh: sqlite3.Connection) -> None:
    book(wh, "RCV-TODAY", expected_at=TODAY)
    book(wh, "RCV-LATE", expected_at=YESTERDAY)
    book(wh, "RCV-FUTURE", expected_at=TOMORROW)
    book(wh, "RCV-UNSCHED")
    book(wh, "RCV-DONE", expected_at=TODAY)
    receiving.cancel_receipt(wh, reference="RCV-DONE")
    schedule = receiving_reports.dock_schedule(wh)
    by_ref = {row["reference"]: row for row in schedule}
    assert set(by_ref) == {"RCV-TODAY", "RCV-LATE", "RCV-UNSCHED"}
    assert by_ref["RCV-LATE"]["overdue"] is True
    assert by_ref["RCV-TODAY"]["overdue"] is False
    assert by_ref["RCV-UNSCHED"]["unscheduled"] is True
    assert schedule[-1]["reference"] == "RCV-UNSCHED"


def test_discrepancies_report(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh, "RCV-1")
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=30,
        location_code="FZ-A01",
        damaged_qty=4,
        damaged_location_code="FZ-Q01",
    )
    receiving.complete_receipt(wh, reference="RCV-1", short_close=True, note="short")
    clean = open_receipt(wh, "RCV-2")
    receiving.receive_line(
        wh,
        reference="RCV-2",
        line_id=first_line_id(clean),
        qty=40,
        location_code="FZ-A01",
    )
    receiving.complete_receipt(wh, reference="RCV-2")
    report = receiving_reports.discrepancies(wh, start=YESTERDAY, end=TOMORROW)
    assert report["totals"] == {
        "short_qty": 6,
        "over_qty": 0,
        "damaged_qty": 4,
        "line_count": 1,
        "receipt_count": 1,
    }
    assert report["lines"][0]["reference"] == "RCV-1"
    empty = receiving_reports.discrepancies(
        wh,
        start=(today_utc() - timedelta(days=30)).isoformat(),
        end=(today_utc() - timedelta(days=20)).isoformat(),
    )
    assert empty["lines"] == []
    with pytest.raises(ValidationError, match="must not be after"):
        receiving_reports.discrepancies(wh, start=TOMORROW, end=TODAY)


def test_suggest_putaway_ranking_and_filters(wh: sqlite3.Connection) -> None:
    # Existing stock of the same lot in the small location, and of the
    # same product (another lot) in the blast chamber.
    summary = open_receipt(wh, "RCV-1")
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=5,
        location_code="FZ-A02",
    )
    other = book(wh, "RCV-2", lines=(peas_line(10, lot="L200"),))
    receiving.arrive_receipt(wh, reference="RCV-2")
    receiving.start_receiving(wh, reference="RCV-2")
    receiving.receive_line(
        wh,
        reference="RCV-2",
        line_id=first_line_id(other),
        qty=10,
        location_code="BL-A01",
    )
    suggestions = receiving_reports.suggest_putaway(
        wh, reference="RCV-1", line_id=first_line_id(summary), limit=10
    )
    codes = [entry["location_code"] for entry in suggestions]
    assert codes[0] == "FZ-A02"  # same lot consolidates first
    assert codes[1] == "BL-A01"  # then same product
    assert "CH-A01" not in codes  # chiller cannot hold frozen
    assert "AM-A01" not in codes
    assert "FZ-Q01" not in codes  # quarantine is not putaway
    assert "FZ-DOCK" not in codes
    assert "FZ-BLK" not in codes  # blocked
    assert "FZ2-A01" not in codes  # maintenance chamber
    assert codes[-1] == "FZ-BULK"  # unlimited ranks after rated space
    bulk = suggestions[-1]
    assert bulk["free_units"] is None
    assert bulk["unlimited"] is True
    # A quantity that only fits the big rated location and the bulk floor.
    big = receiving_reports.suggest_putaway(
        wh, reference="RCV-1", line_id=first_line_id(summary), qty=95, limit=10
    )
    assert [entry["location_code"] for entry in big] == ["FZ-A01", "FZ-BULK"]
    assert all(entry["fits_qty"] for entry in big)
    with pytest.raises(ValidationError, match="greater than zero"):
        receiving_reports.suggest_putaway(
            wh, reference="RCV-1", line_id=first_line_id(summary), qty=0
        )
