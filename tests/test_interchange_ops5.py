"""Snapshot v10 completeness: mapping, purchasing, cross-dock."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer
from frostline.errors import ValidationError
from frostline.interchange_import import _HANDLERS

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

# Receipts, orders, and allocations are not snapshot entities, so
# a restore seeds them (and the chamber, locations, customer,
# product, and lot they name) before importing, the same way rate
# cards and invoices are seeded for currency records.
PARENTS = """
INSERT INTO chambers (id, code, name, kind, temp_min_milli,
    temp_max_milli, target_milli, status, created_at) VALUES
    (1, 'FRZ-1', 'Freezer 1', 'freezer', -25000, -18000, -20000,
     'active', '2026-01-01T00:00:00Z');
INSERT INTO locations (id, chamber_id, code, kind,
    capacity_units, status, created_at) VALUES
    (1, 1, 'DOCK-1', 'dock', 500, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 1, 'DOCK-2', 'dock', 500, 'active',
     '2026-01-01T00:00:00Z'),
    (3, 1, 'SHELF-1', 'shelf', 500, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO products (id, customer_id, sku, name, temp_class,
    status, created_at) VALUES
    (1, 1, 'SKU-1', 'Frozen peas', 'frozen', 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO lots (id, product_id, lot_code, expiry_date,
    received_at, status, created_at) VALUES
    (1, 1, 'LOT-1', '2027-06-01', '2026-12-19T08:00:00Z',
     'available', '2026-12-19T08:00:00Z');
INSERT INTO receipts (id, customer_id, reference, status,
    created_at) VALUES
    (1, 1, 'RCV-1', 'completed', '2026-12-18T08:00:00Z'),
    (2, 1, 'RCV-2', 'receiving', '2026-12-25T08:00:00Z');
INSERT INTO receipt_lines (id, receipt_id, product_id, lot_code,
    expiry_date, expected_qty, received_qty, damaged_qty) VALUES
    (1, 1, 1, 'LOT-1', '2027-06-01', 100, 100, 0),
    (2, 2, 1, 'LOT-1', '2027-06-01', 50, 20, 5);
INSERT INTO orders (id, customer_id, reference, status,
    created_at) VALUES
    (1, 1, 'ORD-1', 'confirmed', '2026-12-18T09:00:00Z');
INSERT INTO order_lines (id, order_id, product_id, qty_ordered,
    qty_picked, qty_shipped) VALUES (1, 1, 1, 60, 30, 0);
INSERT INTO allocations (id, order_line_id, lot_id, location_id,
    qty_units, status, created_at) VALUES
    (1, 1, 1, 1, 30, 'picked', '2026-12-20T10:00:00Z'),
    (2, 1, 1, 1, 10, 'reserved', '2026-12-26T09:30:00Z'),
    (3, 1, 1, 1, 10, 'reserved', '2026-12-26T09:30:00Z');
"""


def seed_ops5(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO sensors (id, chamber_id, code, name,
            installed_at, last_calibrated_at, calibration_due_at,
            status, created_at) VALUES
            (1, 1, 'SEN-1', 'Probe 1', '2026-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z', '2026-11-28T00:00:00Z',
             'active', '2026-01-01T00:00:00Z'),
            (2, 1, 'SEN-2', 'Probe 2', '2025-01-01T00:00:00Z',
             '2025-06-01T00:00:00Z', '2025-11-28T00:00:00Z',
             'retired', '2025-01-01T00:00:00Z');
        INSERT INTO mapping_studies (id, number, chamber_id,
            protocol, status, window_start, window_end,
            tolerance_milli, min_readings, verdict, started_at,
            completed_at, cancelled_at, note, created_at) VALUES
            (1, 'MAP-2026-0001', 1, 'loaded, doors cycled',
             'completed', '2026-12-01T00:00:00Z',
             '2026-12-03T00:00:00Z', 2000, 2, 'pass',
             '2026-12-01T00:00:00Z', '2026-12-03T01:00:00Z', '',
             '', '2026-11-25T00:00:00Z'),
            (2, 'MAP-2026-0002', 1, '', 'draft',
             '2027-01-05T00:00:00Z', '2027-01-07T00:00:00Z',
             2000, 2, '', '', '', '', '',
             '2026-12-20T00:00:00Z');
        INSERT INTO mapping_placements (id, study_id, sensor_id,
            label, logger_code, zone, level, height_mm, note,
            created_at) VALUES
            (1, 1, 1, 'P-1', '', 'north', 'top', 2400, '',
             '2026-11-25T01:00:00Z'),
            (2, 1, NULL, 'P-2', 'LOG-9', 'south', 'low', 300, '',
             '2026-11-25T01:05:00Z'),
            (3, 2, NULL, 'P-1', 'LOG-9', '', '', NULL, '',
             '2026-12-20T01:00:00Z');
        INSERT INTO mapping_readings (id, study_id, placement_id,
            recorded_at, temp_milli, source) VALUES
            (1, 1, 1, '2026-12-01T06:00:00Z', -20000, 'import'),
            (2, 1, 1, '2026-12-02T06:00:00Z', -19500, 'import'),
            (3, 1, 2, '2026-12-01T06:00:00Z', -20500, 'import'),
            (4, 1, 2, '2026-12-02T06:00:00Z', -20000, 'manual');
        INSERT INTO sensor_calibration_plans (id, sensor_id,
            interval_days, tolerance_milli, provider, active, note,
            created_at, updated_at) VALUES
            (1, 1, 180, 500, 'CalCo', 1, '',
             '2026-01-02T00:00:00Z', '2026-01-02T00:00:00Z');
        INSERT INTO sensor_calibrations (id, sensor_id,
            certificate_ref, calibrated_at, due_at, interval_days,
            as_found_milli, as_left_milli, tolerance_milli, result,
            provider, note, created_at) VALUES
            (1, 1, 'CERT-1', '2026-06-01T00:00:00Z',
             '2026-11-28T00:00:00Z', 180, 300, 100, 500, 'pass',
             'CalCo', '', '2026-06-01T01:00:00Z'),
            (2, 2, 'CERT-9', '2025-06-01T00:00:00Z',
             '2025-11-28T00:00:00Z', 180, 900, 100, 500,
             'adjusted', 'CalCo', '', '2025-06-01T01:00:00Z');
        INSERT INTO suppliers (id, code, name, email,
            payment_terms_days, status, note, created_at,
            closed_at) VALUES
            (1, 'SUP-1', 'Packaging Co', 'ap@pack.example', 30,
             'active', '', '2026-01-01T00:00:00Z', ''),
            (2, 'SUP-2', 'Old Tape Ltd', '', 14, 'closed', '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO purchase_orders (id, number, supplier_id,
            status, expected_at, note, created_at, approved_at,
            cancelled_at, cancel_reason) VALUES
            (1, 'PO-2026-0001', 1, 'received', '2026-12-10', '',
             '2026-12-01T00:00:00Z', '2026-12-01T01:00:00Z',
             '', ''),
            (2, 'PO-2026-0002', 2, 'cancelled', '', '',
             '2026-05-01T00:00:00Z', '2026-05-01T01:00:00Z',
             '2026-05-02T00:00:00Z', 'no longer needed'),
            (3, 'PO-2026-0003', 1, 'approved', '2026-12-20', '',
             '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z',
             '', '');
        INSERT INTO purchase_order_lines (id, purchase_order_id,
            line_no, item_code, description, qty_ordered,
            unit_cents, qty_received, qty_rejected) VALUES
            (1, 1, 1, 'FILM', 'Stretch film', 10, 500, 10, 1),
            (2, 1, 2, 'GLOVES', '', 5, 200, 5, 0),
            (3, 2, 1, 'TAPE', '', 3, 100, 0, 0),
            (4, 3, 1, 'LABEL', '', 100, 10, 0, 0);
        INSERT INTO purchase_receipts (id, purchase_order_id,
            received_at, reference, note, actor, created_at) VALUES
            (1, 1, '2026-12-10T09:00:00Z', 'DN-1', '', 'sam',
             '2026-12-10T09:05:00Z'),
            (2, 1, '2026-12-12T09:00:00Z', 'DN-2', '', 'lee',
             '2026-12-12T09:05:00Z');
        INSERT INTO purchase_receipt_lines (id, receipt_id,
            purchase_order_line_id, qty_received, qty_rejected)
            VALUES
            (1, 1, 1, 6, 1),
            (2, 1, 2, 5, 0),
            (3, 2, 1, 4, 0);
        INSERT INTO supplier_invoices (id, supplier_id,
            purchase_order_id, invoice_number, issued_at, due_at,
            note, created_at, voided_at, void_reason) VALUES
            (1, 1, 1, 'INV-S1', '2026-12-13', '2027-01-12', '',
             '2026-12-13T01:00:00Z', '', ''),
            (2, 1, 1, 'INV-S2', '2026-12-14', '2027-01-13', '',
             '2026-12-14T01:00:00Z', '2026-12-15T00:00:00Z',
             'duplicate');
        INSERT INTO supplier_invoice_lines (id,
            supplier_invoice_id, purchase_order_line_id,
            description, qty, unit_cents) VALUES
            (1, 1, 1, '', 10, 500),
            (2, 1, NULL, 'freight', 1, 1500),
            (3, 2, 2, '', 5, 200);
        INSERT INTO supplier_payments (id, supplier_invoice_id,
            paid_at, amount_cents, reference, note, actor,
            created_at) VALUES
            (1, 1, '2026-12-20', 2000, 'PAY-1', '', 'sam',
             '2026-12-20T10:00:00Z'),
            (2, 1, '2026-12-20', 2000, 'PAY-1', '', 'sam',
             '2026-12-20T10:00:00Z');
        INSERT INTO crossdock_lanes (id, location_id,
            dwell_sla_minutes, status, note, created_at,
            retired_at) VALUES
            (1, 1, 240, 'active', '', '2026-01-01T00:00:00Z', ''),
            (2, 2, 120, 'retired', '', '2025-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z');
        INSERT INTO crossdock_flows (id, number, receipt_id,
            receipt_line_id, lane_id, order_id, product_id, lot_id,
            status, expected_qty, staged_qty, damaged_qty,
            allocated_qty, dispatched_qty, diverted_qty,
            exception_kind, exception_note, planned_at, staged_at,
            dispatched_at, closed_at, note, created_at) VALUES
            (1, 'XD-2026-0001', 1, 1, 1, 1, 1, 1, 'dispatched',
             100, 100, 0, 30, 30, 70, '', '',
             '2026-12-19T08:00:00Z', '2026-12-19T09:00:00Z',
             '2026-12-20T11:00:00Z', '2026-12-20T11:00:00Z', '',
             '2026-12-19T08:00:00Z'),
            (2, 'XD-2026-0002', 2, 2, 1, 1, 1, 1, 'exception',
             50, 20, 5, 20, 0, 0, 'damaged', 'crushed cases',
             '2026-12-26T08:00:00Z', '2026-12-26T09:00:00Z',
             '', '', '', '2026-12-26T08:00:00Z'),
            (3, 'XD-2026-0003', 1, 1, 2, NULL, 1, NULL,
             'cancelled', 10, 0, 0, 0, 0, 0, '', '',
             '2026-05-01T08:00:00Z', '', '',
             '2026-05-02T08:00:00Z', 'truck cancelled',
             '2026-05-01T08:00:00Z');
        INSERT INTO crossdock_flow_allocations (id, flow_id,
            allocation_id, order_id, qty_units, created_at) VALUES
            (1, 1, 1, 1, 30, '2026-12-20T10:00:00Z'),
            (2, 2, 2, 1, 10, '2026-12-26T09:30:00Z'),
            (3, 2, 3, 1, 10, '2026-12-26T09:30:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_handler_registry_matches_snapshot_entities() -> None:
    assert list(_HANDLERS) == list(interchange.SNAPSHOT_ENTITIES)


def test_snapshot_v10_round_trip_ops5(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("mapping_studies", 2),
        ("mapping_placements", 3),
        ("mapping_readings", 4),
        ("sensor_calibration_plans", 1),
        ("sensor_calibrations", 2),
        ("suppliers", 2),
        ("purchase_orders", 3),
        ("purchase_order_lines", 4),
        ("purchase_receipts", 2),
        ("purchase_receipt_lines", 3),
        ("supplier_invoices", 2),
        ("supplier_invoice_lines", 3),
        ("supplier_payments", 2),
        ("crossdock_lanes", 2),
        ("crossdock_flows", 3),
        ("crossdock_flow_allocations", 3),
    ):
        assert snapshot["counts"][entity] == count, entity
    flow = next(r for r in snapshot["crossdock_flows"] if r["number"] == "XD-2026-0002")
    assert flow["lane_code"] == "DOCK-1"
    assert flow["receipt_reference"] == "RCV-2"
    assert flow["exception_kind"] == "damaged"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["mapping_studies"]["created"] == 2
        assert summary["counts"]["purchase_orders"]["created"] == 3
        assert summary["counts"]["supplier_payments"]["created"] == 2
        assert summary["counts"]["crossdock_flows"]["created"] == 3
        assert summary["counts"]["crossdock_flow_allocations"]["created"] == 3
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["mapping_readings"]["updated"] == 4
        assert converged["counts"]["purchase_receipts"]["updated"] == 2
        assert converged["counts"]["supplier_payments"]["updated"] == 2
        assert converged["counts"]["crossdock_flow_allocations"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["suppliers"]["skipped"] == 2
        assert skipped["counts"]["crossdock_lanes"]["skipped"] == 2
    finally:
        fresh.close()


def test_snapshot_v9_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 9,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["mapping_studies"]["created"] == 0
    assert summary["counts"]["suppliers"]["created"] == 0
    assert summary["counts"]["crossdock_flows"]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def test_snapshot_ops5_mapping_guards(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_study(document: dict) -> None:
        row = document["mapping_studies"][0]
        row["status"] = "running"
        row["completed_at"] = ""
        row["verdict"] = ""

    assert "completed" in rejected(revive_study)

    def reading_outside_window(document: dict) -> None:
        document["mapping_readings"][0]["recorded_at"] = "2026-12-09T06:00:00Z"

    assert "outside the study window" in rejected(reading_outside_window)

    def plan_without_interval(document: dict) -> None:
        del document["sensor_calibration_plans"][0]["interval_days"]

    message = rejected(plan_without_interval)
    assert "calibration plan for sensor" in message
    assert "missing interval_days" in message

    def plan_without_tolerance(document: dict) -> None:
        del document["sensor_calibration_plans"][0]["tolerance_milli"]

    message = rejected(plan_without_tolerance)
    assert "calibration plan for sensor" in message
    assert "missing tolerance_milli" in message

    def certificate_without_tolerance(document: dict) -> None:
        del document["sensor_calibrations"][0]["tolerance_milli"]

    message = rejected(certificate_without_tolerance)
    assert "missing tolerance_milli" in message

    def wrong_result(document: dict) -> None:
        document["sensor_calibrations"][0]["result"] = "fail"

    assert "disagrees" in rejected(wrong_result)

    def wrong_due(document: dict) -> None:
        document["sensor_calibrations"][0]["due_at"] = "2026-12-28T00:00:00Z"

    assert "disagrees" in rejected(wrong_due)

    def new_placement_under_completed(document: dict) -> None:
        document["mapping_placements"].append(
            {
                "study_number": "MAP-2026-0001",
                "label": "P-9",
                "sensor_code": "",
                "logger_code": "LOG-1",
            }
        )
        document["counts"]["mapping_placements"] += 1

    assert "completed" in rejected(new_placement_under_completed)


def test_snapshot_ops5_purchasing_guards(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def reopen_supplier(document: dict) -> None:
        row = next(r for r in document["suppliers"] if r["code"] == "SUP-2")
        row["status"] = "active"
        row["closed_at"] = ""

    assert "closed" in rejected(reopen_supplier)

    def rewrite_frozen_line(document: dict) -> None:
        document["purchase_order_lines"][0]["qty_ordered"] = 99

    assert "frozen" in rejected(rewrite_frozen_line)

    def wrong_supplier_invoice(document: dict) -> None:
        document["supplier_invoices"][0]["supplier_code"] = "SUP-2"

    assert "does not belong" in rejected(wrong_supplier_invoice)

    def pay_void_invoice(document: dict) -> None:
        document["supplier_payments"].append(
            {
                "supplier_code": "SUP-1",
                "invoice_number": "INV-S2",
                "paid_at": "2026-12-21",
                "amount_cents": 100,
                "reference": "PAY-9",
                "note": "",
                "actor": "sam",
                "created_at": "2026-12-21T10:00:00Z",
            }
        )
        document["counts"]["supplier_payments"] += 1

    assert "void" in rejected(pay_void_invoice)


def test_snapshot_ops5_crossdock_guards(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_lane(document: dict) -> None:
        row = next(r for r in document["crossdock_lanes"] if r["location_code"] == "DOCK-2")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_lane)

    def overpromise(document: dict) -> None:
        row = next(r for r in document["crossdock_flows"] if r["number"] == "XD-2026-0002")
        row["allocated_qty"] = 25

    assert "promise more" in rejected(overpromise)

    def rewrite_dispatched(document: dict) -> None:
        row = next(r for r in document["crossdock_flows"] if r["number"] == "XD-2026-0001")
        row["note"] = "rewritten"

    assert "dispatched" in rejected(rewrite_dispatched)

    def lane_not_dock(document: dict) -> None:
        document["crossdock_lanes"].append(
            {"location_code": "SHELF-1", "dwell_sla_minutes": 60, "status": "active"}
        )
        document["counts"]["crossdock_lanes"] += 1

    assert "dock" in rejected(lane_not_dock)


def test_snapshot_ops5_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "crossdock_flow_allocations",
        "crossdock_flows",
        "crossdock_lanes",
        "supplier_payments",
        "supplier_invoice_lines",
        "supplier_invoices",
        "purchase_receipt_lines",
        "purchase_receipts",
        "purchase_order_lines",
        "purchase_orders",
        "suppliers",
        "sensor_calibrations",
        "sensor_calibration_plans",
        "mapping_readings",
        "mapping_placements",
        "mapping_studies",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["mapping_studies"] == []
    assert exported["suppliers"] == []
    assert exported["crossdock_flows"] == []
    with pytest.raises(ValidationError, match="mapping_studies"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="mapping_studies"):
        transfer.export_csv(conn, "mapping_studies")


def test_ops5_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops5(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "mapping_study_incoherent" not in names
    assert "mapping_completed_coverage" not in names
    assert "calibration_certificate_incoherent" not in names
    assert "purchase_order_status_incoherent" not in names
    assert "purchase_receipt_totals_mismatch" not in names
    assert "supplier_invoice_incoherent" not in names
    assert "crossdock_flow_incoherent" not in names
    assert "crossdock_allocation_mismatch" not in names
    assert "calibration_overdue" in names
    assert "purchase_order_expected_overdue" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["mapping_alerts"]["status"] == "degraded"  # calibration due
    assert checks["purchasing_alerts"]["status"] == "degraded"  # expected overdue
    assert checks["crossdock_alerts"]["status"] == "ok"

    for entity in (
        "mapping_studies",
        "mapping_placements",
        "mapping_readings",
        "sensor_calibration_plans",
        "sensor_calibrations",
        "suppliers",
        "purchase_orders",
        "purchase_order_lines",
        "purchase_receipts",
        "purchase_receipt_lines",
        "supplier_invoices",
        "supplier_invoice_lines",
        "supplier_payments",
        "crossdock_lanes",
        "crossdock_flows",
        "crossdock_flow_allocations",
    ):
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "MAP-2026-0001,FRZ-1" in transfer.export_csv(conn, "mapping_studies")
    assert "XD-2026-0002,DOCK-1,RCV-2" in transfer.export_csv(conn, "crossdock_flows")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE purchase_order_lines SET qty_received = 9
            WHERE id = 1;
        UPDATE supplier_invoices SET supplier_id = 2
            WHERE id = 1;
        UPDATE crossdock_flows SET staged_at = '2026-12-26T01:00:00Z'
            WHERE id = 2;
        DELETE FROM mapping_readings WHERE id = 4;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "purchase_receipt_totals_mismatch" in names
    assert "supplier_invoice_incoherent" in names
    assert "crossdock_dwell_breach" in names
    assert "mapping_completed_coverage" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["crossdock_alerts"]["status"] == "degraded"
