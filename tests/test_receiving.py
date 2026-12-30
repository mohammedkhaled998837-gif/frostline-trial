"""Receiving service tests: booking, lifecycle, and receiving units."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import receiving
from frostline.errors import (
    CapacityError,
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.receiving import ReceiptLineInput
from receiving_helpers import (
    FUTURE_EXPIRY,
    PAST_EXPIRY,
    TOMORROW,
    book,
    first_line_id,
    open_receipt,
    peas_line,
    stock_qty,
    wh,
)

__all__ = ["wh"]


# --- booking ---------------------------------------------------------------


def test_create_receipt_with_lines(wh: sqlite3.Connection) -> None:
    summary = book(
        wh,
        "rcv-1",
        lines=(peas_line(40), ReceiptLineInput("MILK", "M9", 10, FUTURE_EXPIRY)),
        expected_at=TOMORROW,
        dock_door="D3",
        carrier="ColdTruck",
    )
    assert summary["reference"] == "RCV-1"
    assert summary["customer_code"] == "ACME"
    assert summary["status"] == "expected"
    assert summary["dock_door"] == "D3"
    assert summary["line_count"] == 2
    assert summary["totals"] == {
        "expected_qty": 50,
        "received_qty": 0,
        "damaged_qty": 0,
        "counted_qty": 0,
        "short_qty": 50,
        "over_qty": 0,
    }
    assert summary["progress_percent"] == 0.0
    line = summary["lines"][0]  # type: ignore[index]
    assert line["sku"] == "PEAS"
    assert line["line_status"] == "pending"


def test_create_duplicate_reference_conflicts(wh: sqlite3.Connection) -> None:
    book(wh)
    with pytest.raises(ConflictError, match="already exists"):
        book(wh, "RCV-1")


@pytest.mark.parametrize("customer", ["SUSP", "CLOSED"])
def test_create_rejects_inactive_customer(wh: sqlite3.Connection, customer: str) -> None:
    with pytest.raises(StateError, match="cannot book"):
        receiving.create_receipt(wh, reference="RCV-X", customer_code=customer)


def test_create_unknown_customer(wh: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        receiving.create_receipt(wh, reference="RCV-X", customer_code="NOPE")


def test_line_product_of_other_customer(wh: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="belongs to customer BETA"):
        book(wh, lines=(ReceiptLineInput("ONLYBETA", "L1", 5, FUTURE_EXPIRY),))


def test_line_unknown_sku_and_discontinued(wh: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        book(wh, lines=(ReceiptLineInput("NOPE", "L1", 5, FUTURE_EXPIRY),))
    with pytest.raises(StateError, match="discontinued"):
        book(wh, "RCV-2", lines=(ReceiptLineInput("OLD", "L1", 5, FUTURE_EXPIRY),))


def test_expired_expiry_rejected_unless_allowed(wh: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="already in the past"):
        book(wh, lines=(peas_line(expiry=PAST_EXPIRY),))
    summary = book(wh, lines=(peas_line(expiry=PAST_EXPIRY),), allow_expired=True)
    assert summary["status"] == "expected"


def test_duplicate_line_and_bad_quantities(wh: sqlite3.Connection) -> None:
    with pytest.raises(ConflictError, match="already has a line"):
        book(wh, lines=(peas_line(10), peas_line(5)))
    with pytest.raises(ValidationError, match="greater than zero"):
        book(wh, "RCV-2", lines=(peas_line(0),))
    with pytest.raises(ValidationError, match="at most 60"):
        book(wh, "RCV-3", lines=(peas_line(lot="L" * 61),))


def test_add_line_window(wh: sqlite3.Connection) -> None:
    book(wh)
    receiving.arrive_receipt(wh, reference="RCV-1")
    line = receiving.add_line(
        wh, reference="RCV-1", line=ReceiptLineInput("MILK", "M9", 10, FUTURE_EXPIRY)
    )
    assert line["sku"] == "MILK"
    receiving.start_receiving(wh, reference="RCV-1")
    with pytest.raises(StateError, match="only be added"):
        receiving.add_line(
            wh, reference="RCV-1", line=ReceiptLineInput("RICE", "R1", 5, FUTURE_EXPIRY)
        )


# --- lifecycle guards --------------------------------------------------------


def test_lifecycle_transition_guards(wh: sqlite3.Connection) -> None:
    summary = book(wh)
    line_id = first_line_id(summary)
    with pytest.raises(StateError, match="start receiving"):
        receiving.start_receiving(wh, reference="RCV-1")
    with pytest.raises(StateError, match="receive against"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=1, location_code="FZ-A01"
        )
    with pytest.raises(StateError, match="complete"):
        receiving.complete_receipt(wh, reference="RCV-1")
    receiving.arrive_receipt(wh, reference="RCV-1")
    with pytest.raises(StateError, match="arrive"):
        receiving.arrive_receipt(wh, reference="RCV-1")
    with pytest.raises(NotFoundError):
        receiving.get_receipt(wh, reference="RCV-404")


# --- receiving ---------------------------------------------------------------


def test_receive_good_units_creates_lot_stock_movement_audit(
    wh: sqlite3.Connection,
) -> None:
    summary = open_receipt(wh)
    result = receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=25,
        location_code="fz-a01",
        actor="sam",
    )
    assert result["location_code"] == "FZ-A01"
    assert result["line"]["received_qty"] == 25
    assert result["line"]["line_status"] == "partial"
    assert result["progress_percent"] == 62.5
    assert stock_qty(wh, "L100", "FZ-A01") == 25
    lot = wh.execute("SELECT * FROM lots WHERE lot_code = 'L100'").fetchone()
    assert lot["status"] == "available"
    assert lot["expiry_date"] == FUTURE_EXPIRY
    assert lot["received_at"]
    movement = wh.execute("SELECT * FROM movements").fetchone()
    assert movement["kind"] == "receive"
    assert movement["qty_units"] == 25
    assert movement["reference"] == "RCV-1"
    assert movement["actor"] == "sam"
    actions = [row["action"] for row in wh.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == [
        "receipt.create",
        "receipt.arrive",
        "receipt.start",
        "receipt.receive",
    ]


def test_receive_second_time_tops_up_same_lot_and_location(
    wh: sqlite3.Connection,
) -> None:
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=25, location_code="FZ-A01")
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=15, location_code="FZ-A01")
    assert stock_qty(wh, "L100", "FZ-A01") == 40
    assert wh.execute("SELECT COUNT(*) AS n FROM lots").fetchone()["n"] == 1
    assert wh.execute("SELECT COUNT(*) AS n FROM stock").fetchone()["n"] == 1


@pytest.mark.parametrize(
    ("sku", "location"),
    [("MILK", "FZ-A01"), ("PEAS", "CH-A01"), ("PEAS", "AM-A01"), ("RICE", "FZ-A01")],
)
def test_temperature_class_chamber_enforced(
    wh: sqlite3.Connection, sku: str, location: str
) -> None:
    summary = book(wh, lines=(ReceiptLineInput(sku, "L1", 10, FUTURE_EXPIRY),))
    receiving.arrive_receipt(wh, reference="RCV-1")
    receiving.start_receiving(wh, reference="RCV-1")
    with pytest.raises(ValidationError, match="cannot be stored"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=first_line_id(summary),
            qty=10,
            location_code=location,
        )
    assert wh.execute("SELECT COUNT(*) AS n FROM stock").fetchone()["n"] == 0


def test_blast_chamber_accepts_frozen(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=first_line_id(summary),
        qty=40,
        location_code="BL-A01",
    )
    assert stock_qty(wh, "L100", "BL-A01") == 40


@pytest.mark.parametrize("location", ["FZ-Q01", "FZ-DOCK"])
def test_good_units_reject_quarantine_and_dock(wh: sqlite3.Connection, location: str) -> None:
    summary = open_receipt(wh)
    with pytest.raises(ValidationError, match="good units cannot"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=first_line_id(summary),
            qty=5,
            location_code=location,
        )


def test_blocked_location_and_maintenance_chamber(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    with pytest.raises(StateError, match="blocked"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=5, location_code="FZ-BLK"
        )
    with pytest.raises(StateError, match="maintenance"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=5, location_code="FZ2-A01"
        )
    with pytest.raises(NotFoundError):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=5, location_code="FZ-Z99"
        )


def test_capacity_enforced_and_unlimited_bulk(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    with pytest.raises(CapacityError, match="10 free"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=11, location_code="FZ-A02"
        )
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=10, location_code="FZ-A02")
    with pytest.raises(CapacityError, match="0 free"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=1, location_code="FZ-A02"
        )
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=30, location_code="FZ-BULK")
    assert stock_qty(wh, "L100", "FZ-BULK") == 30


def test_over_receipt_rejected_unless_allowed(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=40, location_code="FZ-A01")
    with pytest.raises(ConflictError, match="over-receive"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=1, location_code="FZ-A01"
        )
    result = receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=line_id,
        qty=5,
        location_code="FZ-A01",
        allow_over=True,
    )
    assert result["line"]["over_qty"] == 5
    assert result["line"]["line_status"] == "over"
    assert stock_qty(wh, "L100", "FZ-A01") == 45


def test_receive_input_validation(wh: sqlite3.Connection) -> None:
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    with pytest.raises(ValidationError, match="nothing to receive"):
        receiving.receive_line(wh, reference="RCV-1", line_id=line_id)
    with pytest.raises(ValidationError, match="location_code is required"):
        receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=5)
    with pytest.raises(ValidationError, match="qty is zero"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=line_id,
            damaged_qty=2,
            location_code="FZ-A01",
        )
    with pytest.raises(ValidationError, match="damaged_qty is zero"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=line_id,
            qty=2,
            location_code="FZ-A01",
            damaged_location_code="FZ-Q01",
        )
    with pytest.raises(NotFoundError):
        receiving.receive_line(wh, reference="RCV-1", line_id=9999, qty=1, location_code="FZ-A01")


def test_receive_expired_goods_needs_flag(wh: sqlite3.Connection) -> None:
    summary = book(wh, lines=(peas_line(expiry=PAST_EXPIRY),), allow_expired=True)
    receiving.arrive_receipt(wh, reference="RCV-1")
    receiving.start_receiving(wh, reference="RCV-1")
    line_id = first_line_id(summary)
    with pytest.raises(ValidationError, match="already in the past"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=40, location_code="FZ-A01"
        )
    receiving.receive_line(
        wh,
        reference="RCV-1",
        line_id=line_id,
        qty=40,
        location_code="FZ-A01",
        allow_expired=True,
    )
    assert stock_qty(wh, "L100", "FZ-A01") == 40


def test_existing_lot_conflicts(wh: sqlite3.Connection) -> None:
    product_id = wh.execute(
        "SELECT id FROM products WHERE sku = 'PEAS' AND customer_id = "
        "(SELECT id FROM customers WHERE code = 'ACME')"
    ).fetchone()["id"]
    wh.execute(
        "INSERT INTO lots (product_id, lot_code, expiry_date, status, created_at) "
        "VALUES (?, 'L100', '2030-01-01', 'available', '2026-01-01T00:00:00Z')",
        (product_id,),
    )
    wh.commit()
    summary = open_receipt(wh)
    with pytest.raises(ConflictError, match="one expiry date"):
        receiving.receive_line(
            wh,
            reference="RCV-1",
            line_id=first_line_id(summary),
            qty=5,
            location_code="FZ-A01",
        )


def test_quarantined_lot_blocks_and_depleted_lot_reactivates(
    wh: sqlite3.Connection,
) -> None:
    product_id = wh.execute(
        "SELECT p.id FROM products p JOIN customers c ON c.id = p.customer_id "
        "WHERE p.sku = 'PEAS' AND c.code = 'ACME'"
    ).fetchone()["id"]
    wh.execute(
        "INSERT INTO lots (product_id, lot_code, expiry_date, status, created_at) "
        "VALUES (?, 'L100', ?, 'quarantine', '2026-01-01T00:00:00Z')",
        (product_id, FUTURE_EXPIRY),
    )
    wh.commit()
    summary = open_receipt(wh)
    line_id = first_line_id(summary)
    with pytest.raises(StateError, match="quarantine"):
        receiving.receive_line(
            wh, reference="RCV-1", line_id=line_id, qty=5, location_code="FZ-A01"
        )
    wh.execute("UPDATE lots SET status = 'depleted' WHERE lot_code = 'L100'")
    wh.commit()
    receiving.receive_line(wh, reference="RCV-1", line_id=line_id, qty=5, location_code="FZ-A01")
    lot = wh.execute("SELECT status FROM lots WHERE lot_code = 'L100'").fetchone()
    assert lot["status"] == "available"
