"""Snapshot v6 completeness: claims, waves, and recalls."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

PARENTS = """
INSERT INTO chambers (id, code, name, kind, temp_min_milli,
    temp_max_milli, target_milli, status, created_at, site_id) VALUES
    (1, 'FRZ-1', 'Freezer 1', 'freezer', -30000, -18000, -22000,
     'active', '2026-01-01T00:00:00Z', NULL);
INSERT INTO locations (id, chamber_id, code, aisle, rack, level,
    position, kind, capacity_units, status, created_at) VALUES
    (1, 1, 'LOC-1', 'A', '1', '1', '1', 'pallet', 100, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Stores', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
    shelf_life_days, weight_grams, status, created_at) VALUES
    (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 365, 10000,
     'active', '2026-01-01T00:00:00Z');
INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at,
    status, created_at) VALUES
    (1, 1, 'LOT-1', '2027-06-01', '2026-01-05T08:00:00Z',
     'available', '2026-01-05T08:00:00Z'),
    (2, 1, 'LOT-2', '2027-05-01', '2026-01-06T08:00:00Z',
     'quarantine', '2026-01-06T08:00:00Z'),
    (3, 1, 'LOT-3', '2027-04-01', '2026-01-07T08:00:00Z',
     'available', '2026-01-07T08:00:00Z');
"""

ORDERS_AND_EVENTS = """
INSERT INTO orders (id, customer_id, reference, status,
    requested_ship_at, shipped_at, carrier, tracking, priority, note,
    created_at) VALUES
    (1, 1, 'ORD-1', 'confirmed', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (2, 1, 'ORD-2', 'draft', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (3, 1, 'ORD-3', 'confirmed', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (4, 1, 'ORD-4', 'draft', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (5, 1, 'ORD-5', 'picking', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (6, 1, 'ORD-6', 'packed', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (7, 1, 'ORD-7', 'draft', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z'),
    (8, 1, 'ORD-8', 'draft', '', '', '', '', 0, '',
     '2026-12-20T00:00:00Z');
INSERT INTO damage_events (id, lot_id, location_id, qty_units, reason,
    disposition, status, reported_by, reported_at, resolved_at,
    resolution_note) VALUES
    (1, 1, 1, 10, 'thawed on dock', 'quarantine', 'open', 'sam',
     '2026-12-20T09:00:00Z', '', ''),
    (2, 2, 1, 5, 'crushed cases', 'dispose', 'resolved', 'lee',
     '2026-12-19T09:00:00Z', '2026-12-19T12:00:00Z', 'disposed');
"""


def seed_ops(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(ORDERS_AND_EVENTS)
    conn.executescript(
        """
        INSERT INTO sensors (id, chamber_id, code, name, installed_at,
            last_calibrated_at, calibration_due_at, status,
            created_at) VALUES
            (1, 1, 'SEN-1', 'Probe 1', '2026-01-01T00:00:00Z', '', '',
             'active', '2026-01-01T00:00:00Z');
        INSERT INTO excursions (id, chamber_id, sensor_id, started_at,
            ended_at, peak_milli, direction, severity, status,
            acknowledged_by, acknowledged_at, resolved_by,
            resolution_note) VALUES
            (1, 1, 1, '2026-12-20T08:00:00Z', '2026-12-20T10:00:00Z',
             -9000, 'above', 'major', 'resolved', 'sam',
             '2026-12-20T08:30:00Z', 'sam', 'door sealed');
        INSERT INTO quality_nonconformances (id, number, source,
            severity, status, title, description, raised_by, raised_at,
            containment_note, closed_at, closed_by, closure_note,
            created_at) VALUES
            (1, 'NCR-2026-0001', 'excursion', 'major', 'contained',
             'Thawed peas', '', 'sam', '2026-12-20T11:00:00Z', '', '',
             '', '', '2026-12-20T11:00:00Z');
        INSERT INTO return_authorizations (id, number, customer_id,
            order_id, status, reason, restock_fee_bp,
            suggested_credit_cents, credit_note_number, note,
            authorized_at, received_at, inspected_at, closed_at,
            cancelled_at, created_at, updated_at) VALUES
            (1, 'RMA-2026-0001', 1, NULL, 'received', 'recall', 0, 0,
             '', '', '2026-12-21T00:00:00Z', '2026-12-22T00:00:00Z',
             '', '', '', '2026-12-21T00:00:00Z',
             '2026-12-22T00:00:00Z'),
            (2, 'RMA-2026-0002', 2, NULL, 'received', 'recall', 0, 0,
             '', '', '2026-12-21T00:00:00Z', '2026-12-22T00:00:00Z',
             '', '', '', '2026-12-21T00:00:00Z',
             '2026-12-22T00:00:00Z');
        INSERT INTO insurance_policies (id, code, insurer,
            coverage_kind, deductible_cents, limit_cents, valid_from,
            valid_to, status, note, created_at, cancelled_at) VALUES
            (1, 'POL-EXC', 'North Mutual', 'excursion', 1000, 100000,
             '2026-01-01', '2026-12-31', 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'POL-OLD', 'North Mutual', 'equipment', 0, 50000,
             '2025-01-01', '2025-12-31', 'cancelled', '',
             '2025-01-01T00:00:00Z', '2025-12-31T00:00:00Z');
        INSERT INTO insurance_claims (id, number, policy_id, cause,
            status, incident_start_at, incident_end_at, description,
            deductible_cents, approved_cents, payout_cents,
            payout_date, payout_reference, decision_note, created_by,
            submitted_at, decided_at, paid_at, closed_at, created_at,
            updated_at) VALUES
            (1, 'CLM-2026-0001', 1, 'excursion', 'draft',
             '2026-12-20T08:00:00Z', '2026-12-20T10:00:00Z', 'thaw',
             1000, 0, 0, '', '', '', 'sam', '', '', '', '',
             '2026-12-20T12:00:00Z', '2026-12-25T00:00:00Z'),
            (2, 'CLM-2026-0002', 1, 'excursion', 'submitted',
             '2026-12-19T08:00:00Z', '2026-12-19T09:00:00Z', '',
             1000, 0, 0, '', '', '', 'lee',
             '2026-12-21T00:00:00Z', '', '', '',
             '2026-12-20T12:00:00Z', '2026-12-21T00:00:00Z'),
            (3, 'CLM-2026-0003', 1, 'excursion', 'partially_approved',
             '2026-12-10T08:00:00Z', '2026-12-10T09:00:00Z', '',
             1000, 2000, 500, '2026-12-24', 'PAY-3', 'part', 'sam',
             '2026-12-11T00:00:00Z', '2026-12-15T00:00:00Z', '', '',
             '2026-12-10T12:00:00Z', '2026-12-24T00:00:00Z'),
            (4, 'CLM-2026-0004', 1, 'excursion', 'approved',
             '2026-12-09T08:00:00Z', '2026-12-09T09:00:00Z', '',
             1000, 4000, 0, '', '', '', 'sam',
             '2026-12-10T00:00:00Z', '2026-12-20T00:00:00Z', '', '',
             '2026-12-09T12:00:00Z', '2026-12-20T00:00:00Z'),
            (5, 'CLM-2026-0005', 1, 'excursion', 'paid',
             '2026-12-08T08:00:00Z', '2026-12-08T09:00:00Z', '',
             1000, 2000, 2000, '2026-12-22', 'PAY-5', '', 'sam',
             '2026-12-09T00:00:00Z', '2026-12-15T00:00:00Z',
             '2026-12-22T00:00:00Z', '', '2026-12-08T12:00:00Z',
             '2026-12-22T00:00:00Z'),
            (6, 'CLM-2026-0006', 1, 'excursion', 'closed',
             '2026-12-07T08:00:00Z', '2026-12-07T09:00:00Z', '',
             1000, 1000, 1000, '2026-12-20', 'PAY-6', '', 'sam',
             '2026-12-08T00:00:00Z', '2026-12-12T00:00:00Z',
             '2026-12-20T00:00:00Z', '2026-12-21T00:00:00Z',
             '2026-12-07T12:00:00Z', '2026-12-21T00:00:00Z'),
            (7, 'CLM-2026-0007', 1, 'excursion', 'denied',
             '2026-12-06T08:00:00Z', '2026-12-06T09:00:00Z', '',
             1000, 0, 0, '', '', 'not covered', 'sam',
             '2026-12-07T00:00:00Z', '2026-12-12T00:00:00Z', '', '',
             '2026-12-06T12:00:00Z', '2026-12-12T00:00:00Z');
        INSERT INTO insurance_claim_lines (id, claim_id,
            damage_event_id, lot_id, qty_units, unit_value_cents,
            note) VALUES
            (1, 1, 1, 1, 8, 500, ''),
            (2, 1, NULL, 2, 2, 250, 'lot only'),
            (3, 2, 2, 2, 5, 1000, ''),
            (4, 3, NULL, 1, 10, 400, ''),
            (5, 4, NULL, 1, 5, 1000, ''),
            (6, 5, NULL, 1, 3, 1000, ''),
            (7, 6, NULL, 1, 2, 1000, ''),
            (8, 7, NULL, 1, 1, 100, '');
        INSERT INTO insurance_claim_evidence (id, claim_id, kind,
            reference, excursion_id, note, created_at) VALUES
            (1, 1, 'excursion', '1', 1, '', '2026-12-20T12:00:00Z'),
            (2, 1, 'ncr', 'NCR-2026-0001', NULL, '',
             '2026-12-20T12:00:00Z'),
            (3, 1, 'other', 'PHOTO-9', NULL, 'dock photo',
             '2026-12-20T12:00:00Z'),
            (4, 6, 'other', 'REPORT-6', NULL, '',
             '2026-12-08T12:00:00Z');
        INSERT INTO picking_waves (id, number, status, zone,
            chamber_code, note, labour_task_number, created_at,
            released_at, completed_at, cancelled_at, cancel_reason)
            VALUES
            (1, 'WAVE-2026-0001', 'planned', 'north', 'FRZ-1', '', '',
             '2026-12-25T00:00:00Z', '', '', '', ''),
            (2, 'WAVE-2026-0002', 'released', '', '', '',
             'TASK-2026-0009', '2026-12-24T00:00:00Z',
             '2026-12-25T00:00:00Z', '', '', ''),
            (3, 'WAVE-2026-0003', 'picking', '', '', '', '',
             '2026-12-24T00:00:00Z', '2026-12-25T06:00:00Z', '', '',
             ''),
            (4, 'WAVE-2026-0004', 'completed', '', '', '', '',
             '2026-12-20T00:00:00Z', '2026-12-21T00:00:00Z',
             '2026-12-21T12:00:00Z', '', ''),
            (5, 'WAVE-2026-0005', 'cancelled', '', '', '', '',
             '2026-12-20T00:00:00Z', '', '',
             '2026-12-20T12:00:00Z', 'no truck');
        INSERT INTO wave_orders (id, wave_id, order_id, status,
            failure_reason, added_at, reserved_at, removed_at,
            remove_reason) VALUES
            (1, 1, 1, 'pending', '', '2026-12-25T01:00:00Z', '', '',
             ''),
            (2, 1, 2, 'removed', '', '2026-12-25T01:00:00Z', '',
             '2026-12-25T02:00:00Z', 'customer hold'),
            (3, 2, 3, 'reserved', '', '2026-12-24T01:00:00Z',
             '2026-12-25T00:00:00Z', '', ''),
            (4, 2, 4, 'failed', 'short stock',
             '2026-12-24T01:00:00Z', '', '', ''),
            (5, 3, 5, 'picking', '', '2026-12-24T01:00:00Z',
             '2026-12-25T06:00:00Z', '', ''),
            (6, 4, 6, 'done', '', '2026-12-20T01:00:00Z',
             '2026-12-21T00:00:00Z', '', ''),
            (7, 4, 7, 'removed', '', '2026-12-20T01:00:00Z', '',
             '2026-12-20T02:00:00Z', 'duplicate'),
            (8, 5, 8, 'removed', '', '2026-12-20T01:00:00Z', '',
             '2026-12-20T12:00:00Z', 'wave cancelled');
        INSERT INTO recalls (id, number, product_id, status, severity,
            reason, scope_lot_codes, scope_expiry_from,
            scope_expiry_to, scope_received_from, scope_received_to,
            write_off_reason, note, opened_at, contained_at, closed_at,
            cancelled_at, created_at, updated_at) VALUES
            (1, 'REC-2026-0001', 1, 'open', 'high', 'thaw event',
             'LOT-1,LOT-2', '', '', '', '', '', '',
             '2026-12-21T00:00:00Z', '', '', '',
             '2026-12-21T00:00:00Z', '2026-12-22T00:00:00Z'),
            (2, 'REC-2026-0002', 1, 'contained', 'critical',
             'supplier alert', '', '2027-04-01', '2027-04-30', '', '',
             '', '', '2026-12-20T00:00:00Z', '2026-12-21T00:00:00Z',
             '', '', '2026-12-20T00:00:00Z', '2026-12-21T00:00:00Z'),
            (3, 'REC-2026-0003', 1, 'closed', 'medium', 'label error',
             'LOT-1', '', '', '', '', 'customer unreachable', '',
             '2026-12-10T00:00:00Z', '2026-12-11T00:00:00Z',
             '2026-12-18T00:00:00Z', '', '2026-12-10T00:00:00Z',
             '2026-12-18T00:00:00Z'),
            (4, 'REC-2026-0004', 1, 'cancelled', 'low', 'false alarm',
             'LOT-2', '', '', '', '', '', 'cancelled: lab cleared it',
             '2026-12-15T00:00:00Z', '', '',
             '2026-12-16T00:00:00Z', '2026-12-15T00:00:00Z',
             '2026-12-16T00:00:00Z');
        INSERT INTO recall_lots (id, recall_id, lot_id, lot_code,
            lot_status_at_open, on_hand_units_at_open,
            shipped_units_at_open, containment, containment_note,
            contained_at) VALUES
            (1, 1, 1, 'LOT-1', 'available', 10, 6, 'pending', '', ''),
            (2, 1, 2, 'LOT-2', 'quarantine', 4, 0, 'blocked',
             'reserved stock', '2026-12-21T06:00:00Z'),
            (3, 2, 3, 'LOT-3', 'available', 7, 4, 'quarantined', '',
             '2026-12-21T00:00:00Z'),
            (4, 3, 1, 'LOT-1', 'quarantine', 9, 2,
             'already_quarantined', '', '2026-12-11T00:00:00Z'),
            (5, 4, 2, 'LOT-2', 'quarantine', 4, 0, 'pending', '', '');
        INSERT INTO recall_exposures (id, recall_id, customer_id,
            order_reference, lot_id, shipped_units, returned_units,
            destroyed_units, written_off_units, notified_at, note)
            VALUES
            (1, 1, 1, 'ORD-1', 1, 6, 2, 1, 0, '', ''),
            (2, 2, 2, 'ORD-9', 3, 4, 4, 0, 0,
             '2026-12-21T01:00:00Z', ''),
            (3, 3, 1, 'ORD-10', 1, 2, 0, 0, 2,
             '2026-12-11T01:00:00Z', '');
        INSERT INTO recall_recoveries (id, recall_id, exposure_id,
            kind, qty_units, reference, reason, recorded_by,
            recorded_at) VALUES
            (1, 1, 1, 'returned', 2, 'RMA-2026-0001', '', 'sam',
             '2026-12-22T00:00:00Z'),
            (2, 1, 1, 'destroyed', 1, '', 'spoiled at customer',
             'sam', '2026-12-22T01:00:00Z'),
            (3, 2, 2, 'returned', 4, 'RMA-2026-0002', '', 'lee',
             '2026-12-22T00:00:00Z'),
            (4, 3, 3, 'written_off', 2, '', 'customer unreachable',
             'sam', '2026-12-18T00:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v6_round_trip_ops(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["insurance_policies"] == 2
    assert snapshot["counts"]["insurance_claims"] == 7
    assert snapshot["counts"]["insurance_claim_lines"] == 8
    assert snapshot["counts"]["insurance_claim_evidence"] == 4
    assert snapshot["counts"]["picking_waves"] == 5
    assert snapshot["counts"]["wave_orders"] == 8
    assert snapshot["counts"]["recalls"] == 4
    assert snapshot["counts"]["recall_lots"] == 5
    assert snapshot["counts"]["recall_exposures"] == 3
    assert snapshot["counts"]["recall_recoveries"] == 4
    line = next(
        row
        for row in snapshot["insurance_claim_lines"]
        if row["claim_number"] == "CLM-2026-0001" and row["event_lot_code"]
    )
    assert line["event_location_code"] == "LOC-1"
    assert line["event_reason"] == "thawed on dock"

    fresh = db_module.connect(":memory:")
    try:
        # Orders and damage events are not snapshot entities; seed
        # them (and the parents they point at) like invoices.
        fresh.executescript(PARENTS)
        fresh.executescript(ORDERS_AND_EVENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["insurance_claims"]["created"] == 7
        assert summary["counts"]["wave_orders"]["created"] == 8
        assert summary["counts"]["recall_recoveries"]["created"] == 4
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["insurance_policies"]["updated"] == 2
        assert converged["counts"]["picking_waves"]["updated"] == 5
        assert converged["counts"]["recalls"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["insurance_claim_lines"]["skipped"] == 8
        assert skipped["counts"]["recall_recoveries"]["skipped"] == 4
    finally:
        fresh.close()


def test_snapshot_v5_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 5,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["insurance_claims"]["created"] == 0
    assert summary["counts"]["picking_waves"]["created"] == 0
    assert summary["counts"]["recalls"]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def test_snapshot_ops_claims_guards(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_policy(document: dict) -> None:
        row = next(r for r in document["insurance_policies"] if r["code"] == "POL-OLD")
        row["status"] = "active"
        row["cancelled_at"] = ""

    assert "cancelled" in rejected(revive_policy)

    def reopen_claim(document: dict) -> None:
        row = next(r for r in document["insurance_claims"] if r["number"] == "CLM-2026-0006")
        row["status"] = "paid"
        row["closed_at"] = ""

    assert "closed" in rejected(reopen_claim)

    def approval_over_net(document: dict) -> None:
        row = next(r for r in document["insurance_claims"] if r["number"] == "CLM-2026-0004")
        row["approved_cents"] = 4001

    assert "net claimed" in rejected(approval_over_net)

    def double_recovery(document: dict) -> None:
        row = copy.deepcopy(
            next(
                r
                for r in document["insurance_claim_lines"]
                if r["claim_number"] == "CLM-2026-0001" and r["event_lot_code"]
            )
        )
        row["claim_number"] = "CLM-2026-0002"
        document["insurance_claim_lines"].append(row)
        document["counts"]["insurance_claim_lines"] += 1

    assert "recovered twice" in rejected(double_recovery)

    def claim_outside_policy(document: dict) -> None:
        row = next(r for r in document["insurance_claims"] if r["number"] == "CLM-2026-0001")
        row["incident_start_at"] = "2027-01-01T08:00:00Z"
        row["incident_end_at"] = "2027-01-01T09:00:00Z"

    assert "outside policy" in rejected(claim_outside_policy)


def test_snapshot_ops_waves_recall_guards(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def completed_wave_open_member(document: dict) -> None:
        row = next(
            r
            for r in document["wave_orders"]
            if r["wave_number"] == "WAVE-2026-0004" and r["status"] == "done"
        )
        row["status"] = "reserved"

    assert "children cannot be rewritten" in rejected(completed_wave_open_member)

    def order_in_two_open_waves(document: dict) -> None:
        row = copy.deepcopy(
            next(r for r in document["wave_orders"] if r["order_reference"] == "ORD-1")
        )
        row["wave_number"] = "WAVE-2026-0002"
        document["wave_orders"].append(row)
        document["counts"]["wave_orders"] += 1

    assert "one open wave" in rejected(order_in_two_open_waves)

    def member_missing_order(document: dict) -> None:
        row = next(r for r in document["wave_orders"] if r["order_reference"] == "ORD-1")
        row["order_reference"] = "ORD-404"

    assert "ORD-404" in rejected(member_missing_order)

    def recovery_over_outstanding(document: dict) -> None:
        row = next(r for r in document["recall_exposures"] if r["recall_number"] == "REC-2026-0001")
        row["returned_units"] = 6

    assert "accounts for" in rejected(recovery_over_outstanding)

    def closed_recall_outstanding(document: dict) -> None:
        row = next(r for r in document["recall_exposures"] if r["recall_number"] == "REC-2026-0003")
        row["written_off_units"] = 1
        recovery = next(
            r for r in document["recall_recoveries"] if r["recall_number"] == "REC-2026-0003"
        )
        recovery["qty_units"] = 1

    assert "children cannot be rewritten" in rejected(closed_recall_outstanding)

    def reopen_recall(document: dict) -> None:
        row = next(r for r in document["recalls"] if r["number"] == "REC-2026-0003")
        row["status"] = "contained"
        row["closed_at"] = ""

    assert "closed" in rejected(reopen_recall)

    def recovery_unknown_rma(document: dict) -> None:
        row = next(
            r
            for r in document["recall_recoveries"]
            if r["kind"] == "returned" and r["recall_number"] == "REC-2026-0001"
        )
        row["reference"] = "RMA-2026-9999"

    assert "RMA-2026-9999" in rejected(recovery_unknown_rma)


def test_snapshot_missing_ops_tables_typed_error(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.executescript(
        "DROP TABLE recall_recoveries;"
        "DROP TABLE recall_exposures;"
        "DROP TABLE recall_lots;"
        "DROP TABLE recalls;"
        "DROP TABLE wave_orders;"
        "DROP TABLE picking_waves;"
        "DROP TABLE insurance_claim_evidence;"
        "DROP TABLE insurance_claim_lines;"
        "DROP TABLE insurance_claims;"
        "DROP TABLE insurance_policies;"
    )
    exported = interchange.export_snapshot(conn)
    assert exported["insurance_claims"] == []
    assert exported["picking_waves"] == []
    assert exported["recalls"] == []
    with pytest.raises(ValidationError, match="no insurance_policies table"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="no insurance_claims, insurance_policies table"):
        transfer.export_csv(conn, "insurance_claims")


def test_doctor_health_and_csv_ops(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    for entity, needle in (
        ("insurance_policies", "POL-EXC"),
        ("insurance_claims", "CLM-2026-0001"),
        ("insurance_claim_lines", "thawed on dock"),
        ("insurance_claim_evidence", "NCR-2026-0001"),
        ("picking_waves", "WAVE-2026-0001"),
        ("wave_orders", "ORD-1"),
        ("recalls", "REC-2026-0001"),
        ("recall_lots", "blocked"),
        ("recall_exposures", "ORD-9"),
        ("recall_recoveries", "RMA-2026-0001"),
    ):
        text = transfer.export_csv(conn, entity)
        assert needle in text, entity

    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "wave_member_failed" in checks
    assert "recall_lot_blocked" in checks
    assert "recall_exposure_unnotified" in checks
    assert "claim_approval_over_net" not in checks
    assert "claim_damage_event_double_claimed" not in checks
    assert "wave_completed_open_members" not in checks
    assert "recall_closed_outstanding" not in checks
    assert "recall_recovery_ledger_mismatch" not in checks

    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["claims_alerts"]["status"] == "ok"
    assert by_name["waves_alerts"]["status"] == "degraded"
    assert by_name["waves_alerts"]["failed_members"] == 1
    assert by_name["recall_alerts"]["status"] == "degraded"
    assert by_name["recall_alerts"]["blocked_lots"] == 1

    conn.executescript(
        "UPDATE insurance_claims SET approved_cents = 99999 "
        "WHERE number = 'CLM-2026-0004';"
        "UPDATE insurance_claims SET updated_at = '2026-10-01T00:00:00Z' "
        "WHERE number = 'CLM-2026-0001';"
        "UPDATE wave_orders SET status = 'reserved' "
        "WHERE wave_id = 4 AND order_id = 6;"
        "UPDATE recall_exposures SET written_off_units = 1 "
        "WHERE recall_id = 3;"
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "claim_approval_over_net" in checks
    assert "claim_draft_stale" in checks
    assert "wave_completed_open_members" in checks
    assert "recall_closed_outstanding" in checks
    assert "recall_recovery_ledger_mismatch" in checks
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["claims_alerts"]["status"] == "degraded"
    assert by_name["claims_alerts"]["stale_claims"] == 1
