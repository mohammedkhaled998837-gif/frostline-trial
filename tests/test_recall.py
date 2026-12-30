"""Service tests for lot recall management."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import recall, recall_recovery, recall_reports
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.recall_schema import apply_recall_schema, require_recall_schema
from helpers import (
    seed_chamber,
    seed_customer,
    seed_location,
    seed_lot,
    seed_order,
    seed_product,
    seed_stock_row,
)


@pytest.fixture()
def warehouse(conn: sqlite3.Connection) -> sqlite3.Connection:
    apply_recall_schema(conn)
    chamber = seed_chamber(conn, "FZ-01", kind="freezer")
    location = seed_location(conn, chamber, "A-01-1", kind="pallet")
    customer = seed_customer(
        conn,
        "ACME",
    )
    conn.execute(
        "UPDATE customers SET email = 'ops@acme.example', phone = '+1-555' WHERE id = ?",
        (customer,),
    )
    product = seed_product(conn, customer, "SKU-1", temp_class="frozen")
    lot1 = seed_lot(
        conn, product, "LOT-1", expiry_date="2027-02-01", received_at="2026-12-01T08:00:00Z"
    )
    lot2 = seed_lot(
        conn, product, "LOT-2", expiry_date="2027-05-01", received_at="2026-12-10T08:00:00Z"
    )
    seed_lot(conn, product, "LOT-3", expiry_date="", received_at="2026-12-20T08:00:00Z")
    seed_stock_row(conn, lot_id=lot1, location_id=location, qty=70)
    seed_stock_row(conn, lot_id=lot2, location_id=location, qty=50)
    order = seed_order(conn, customer, "ORD-1", status="shipped")
    line = conn.execute(
        "INSERT INTO order_lines (order_id, product_id, qty_ordered, qty_picked, "
        "qty_shipped) VALUES (?, ?, 30, 30, 30)",
        (order, product),
    ).lastrowid
    conn.execute(
        "INSERT INTO allocations (order_line_id, lot_id, location_id, qty_units, "
        "status, created_at) VALUES (?, ?, ?, 30, 'shipped', '2026-12-20T09:00:00Z')",
        (line, lot1, location),
    )
    conn.commit()
    return conn


def open_lot1(conn: sqlite3.Connection) -> dict:
    return recall.open_recall(
        conn,
        customer_code="ACME",
        sku="SKU-1",
        reason="listeria test positive",
        severity="critical",
        lot_codes=["LOT-1"],
    )


def seed_rma(
    conn: sqlite3.Connection, number: str = "RMA-2026-0003", status: str = "received"
) -> None:
    customer = conn.execute("SELECT id FROM customers WHERE code = 'ACME'").fetchone()
    conn.execute(
        "INSERT INTO return_authorizations (number, customer_id, status, reason, "
        "authorized_at, created_at, updated_at) VALUES (?, ?, ?, 'recall', "
        "'2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')",
        (number, customer["id"], status),
    )
    conn.commit()


def test_open_snapshots_lots_and_exposures(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    assert opened["number"].startswith("REC-")
    assert opened["status"] == "open"
    assert opened["affected_lot_count"] == 1
    lot = opened["lots"][0]
    assert lot["lot_code"] == "LOT-1"
    assert lot["on_hand_units_at_open"] == 70
    assert lot["shipped_units_at_open"] == 30
    assert opened["shipped_units"] == 30
    assert opened["outstanding_units"] == 30
    exposure = opened["exposures"][0]
    assert exposure["customer_code"] == "ACME"
    assert exposure["order_reference"] == "ORD-1"
    assert exposure["outstanding_units"] == 30


def test_scope_by_expiry_and_received_window(warehouse: sqlite3.Connection) -> None:
    by_expiry = recall.open_recall(
        warehouse,
        customer_code="ACME",
        sku="SKU-1",
        reason="label error",
        expiry_from="2027-01-01",
        expiry_to="2027-03-31",
    )
    assert [lot["lot_code"] for lot in by_expiry["lots"]] == ["LOT-1"]
    by_received = recall.open_recall(
        warehouse,
        customer_code="ACME",
        sku="SKU-1",
        reason="dock temperature abuse",
        received_from="2026-12-05",
        received_to="2026-12-31",
    )
    assert [lot["lot_code"] for lot in by_received["lots"]] == ["LOT-2", "LOT-3"]
    everything = recall.open_recall(
        warehouse, customer_code="ACME", sku="SKU-1", reason="supplier notice"
    )
    assert everything["affected_lot_count"] == 3


def test_open_rejects_empty_scope_and_bad_ranges(warehouse: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="matches no lots"):
        recall.open_recall(
            warehouse,
            customer_code="ACME",
            sku="SKU-1",
            reason="typo",
            lot_codes=["LOT-99"],
        )
    with pytest.raises(ValidationError, match="after it ends"):
        recall.open_recall(
            warehouse,
            customer_code="ACME",
            sku="SKU-1",
            reason="typo",
            expiry_from="2027-05-01",
            expiry_to="2027-01-01",
        )
    with pytest.raises(NotFoundError):
        recall.open_recall(warehouse, customer_code="ACME", sku="NOPE", reason="x")


def test_contain_quarantines_and_blocks_allocation(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    contained = recall.contain_recall(warehouse, opened["number"])
    assert contained["status"] == "contained"
    assert contained["lots"][0]["containment"] == "quarantined"
    assert contained["lots"][0]["current_lot_status"] == "quarantine"
    # Re-running containment is idempotent.
    again = recall.contain_recall(warehouse, opened["number"])
    assert again["status"] == "contained"
    assert again["lots"][0]["containment"] == "quarantined"


def test_contain_blocked_by_reservations_stays_open(warehouse: sqlite3.Connection) -> None:
    warehouse.execute("UPDATE stock SET reserved_units = 10 WHERE qty_units = 70")
    warehouse.commit()
    opened = open_lot1(warehouse)
    blocked = recall.contain_recall(warehouse, opened["number"])
    assert blocked["status"] == "open"
    assert blocked["blocked_lot_count"] == 1
    assert "reserved" in blocked["lots"][0]["containment_note"]
    warehouse.execute("UPDATE stock SET reserved_units = 0")
    warehouse.commit()
    contained = recall.contain_recall(warehouse, opened["number"])
    assert contained["status"] == "contained"
    assert contained["blocked_lot_count"] == 0


def test_recovery_and_close_lifecycle(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    number = opened["number"]
    recall.contain_recall(warehouse, number)
    with pytest.raises(StateError, match="unaccounted"):
        recall_recovery.close_recall(warehouse, number)
    seed_rma(warehouse)
    recovered = recall_recovery.record_recovery(
        warehouse,
        number,
        customer_code="ACME",
        order_reference="ORD-1",
        lot_code="LOT-1",
        kind="returned",
        qty=20,
        reference="RMA-2026-0003",
    )
    assert recovered["outstanding_units"] == 10
    recovered = recall_recovery.record_recovery(
        warehouse,
        number,
        customer_code="ACME",
        order_reference="ORD-1",
        lot_code="LOT-1",
        kind="destroyed",
        qty=10,
        reference="CERT-9",
        reason="destroyed at customer site, certificate filed",
    )
    assert recovered["outstanding_units"] == 0
    closed = recall_recovery.close_recall(warehouse, number)
    assert closed["status"] == "closed"
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["recovery_rate_bp"] == 10000
    assert summary["returned_units"] == 20
    assert summary["destroyed_units"] == 10
    # Lots stay quarantined after closure.
    lot = warehouse.execute("SELECT status FROM lots WHERE lot_code = 'LOT-1'").fetchone()
    assert lot["status"] == "quarantine"


def test_close_with_write_off_reason(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    recall.contain_recall(warehouse, opened["number"])
    closed = recall_recovery.close_recall(
        warehouse,
        opened["number"],
        write_off_reason="customer confirmed consumption before notice",
    )
    assert closed["status"] == "closed"
    assert closed["outstanding_units"] == 0
    assert closed["exposures"][0]["written_off_units"] == 30
    ledger = warehouse.execute("SELECT kind, qty_units, reason FROM recall_recoveries").fetchall()
    assert [(row["kind"], row["qty_units"]) for row in ledger] == [("written_off", 30)]


def test_recovery_guards(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    number = opened["number"]
    base = {
        "customer_code": "ACME",
        "order_reference": "ORD-1",
        "lot_code": "LOT-1",
    }
    with pytest.raises(ValidationError, match="RMA number"):
        recall_recovery.record_recovery(warehouse, number, kind="returned", qty=1, **base)
    with pytest.raises(ValidationError, match="does not exist"):
        recall_recovery.record_recovery(
            warehouse, number, kind="returned", qty=1, reference="RMA-2026-9999", **base
        )
    with pytest.raises(ValidationError, match="need a --reason"):
        recall_recovery.record_recovery(warehouse, number, kind="destroyed", qty=1, **base)
    with pytest.raises(ValidationError, match="still outstanding"):
        recall_recovery.record_recovery(
            warehouse, number, kind="written_off", qty=31, reason="gone", **base
        )
    with pytest.raises(NotFoundError):
        recall_recovery.record_recovery(
            warehouse,
            number,
            kind="written_off",
            qty=1,
            reason="gone",
            customer_code="ACME",
            order_reference="ORD-404",
            lot_code="LOT-1",
        )


def test_notify_and_notification_list(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    number = opened["number"]
    listing = recall_reports.notification_list(warehouse, number, only_unnotified=True)
    assert listing["customer_count"] == 1
    customer = listing["customers"][0]
    assert customer["customer_email"] == "ops@acme.example"
    assert customer["shipped_units"] == 30
    assert customer["orders"][0]["order_reference"] == "ORD-1"
    recall.mark_notified(warehouse, number)
    assert (
        recall_reports.notification_list(warehouse, number, only_unnotified=True)["customer_count"]
        == 0
    )
    summary = recall_reports.recall_summary(warehouse, number)
    assert summary["exposures_notified"] == 1
    assert summary["customers_exposed"] == 1


def test_cancel_rules(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    cancelled = recall_recovery.cancel_recall(
        warehouse, opened["number"], reason="false alarm, lab retest clean"
    )
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError):
        recall.contain_recall(warehouse, opened["number"])

    second = recall.open_recall(
        warehouse, customer_code="ACME", sku="SKU-1", reason="again", lot_codes=["LOT-2"]
    )
    recall.contain_recall(warehouse, second["number"])
    with pytest.raises(StateError):
        recall_recovery.cancel_recall(warehouse, second["number"], reason="changed mind")


def test_customer_exposure_report(warehouse: sqlite3.Connection) -> None:
    opened = open_lot1(warehouse)
    seed_rma(warehouse)
    recall_recovery.record_recovery(
        warehouse,
        opened["number"],
        customer_code="ACME",
        order_reference="ORD-1",
        lot_code="LOT-1",
        kind="returned",
        qty=15,
        reference="RMA-2026-0003",
    )
    report = recall_reports.customer_exposure(warehouse, customer_code="ACME")
    customer = report["customers"][0]
    assert customer["shipped_units"] == 30
    assert customer["outstanding_units"] == 15
    assert customer["recovery_rate_bp"] == 5000
    aging = recall_reports.open_recall_aging(warehouse)
    assert aging["open_count"] == 1
    assert aging["outstanding_units"] == 15


def test_list_recalls(warehouse: sqlite3.Connection) -> None:
    open_lot1(warehouse)
    rows = recall.list_recalls(warehouse, status="open", customer_code="ACME")
    assert len(rows) == 1
    assert rows[0]["sku"] == "SKU-1"
    assert rows[0]["outstanding_units"] == 30
    assert recall.list_recalls(warehouse, status="closed") == []


def test_schema_guard(conn: sqlite3.Connection) -> None:
    apply_recall_schema(conn)
    apply_recall_schema(conn)  # idempotent
    require_recall_schema(conn)
    conn.execute("DROP TABLE recall_recoveries")
    conn.execute("DROP TABLE recall_exposures")
    conn.execute("DROP TABLE recall_lots")
    conn.execute("DROP TABLE recalls")
    conn.commit()
    with pytest.raises(DatabaseError, match="recall tables are missing"):
        require_recall_schema(conn)
    with pytest.raises(DatabaseError, match="recall tables are missing"):
        recall.list_recalls(conn)
    apply_recall_schema(conn)
    conn.execute("DROP TABLE recall_recoveries")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_recall_schema(conn)
