"""Snapshot v8 completeness: count policies, portal packs, EDI."""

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
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Stores', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO chambers (id, code, name, kind, temp_min_milli,
    temp_max_milli, target_milli, status, created_at) VALUES
    (1, 'FRZ-1', 'Freezer 1', 'freezer', -25000, -18000, -22000,
     'active', '2026-01-01T00:00:00Z');
INSERT INTO locations (id, chamber_id, code, aisle, rack, level,
    position, kind, capacity_units, status, created_at) VALUES
    (1, 1, 'LOC-1', 'A', '01', '1', '01', 'pallet', 100, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 1, 'LOC-2', 'A', '01', '1', '02', 'pallet', 100, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO labour_workers (id, code, name, role,
    hourly_rate_cents, status, note, created_at,
    status_changed_at) VALUES
    (1, 'SAM', 'Sam Counter', 'counter', 2000, 'active', '',
     '2026-01-01T00:00:00Z', '');
INSERT INTO labour_tasks (id, number, kind, title, reference_kind,
    reference_code, planned_minutes, priority, status, worker_id,
    shift_id, window_start, window_end, started_at, completed_at,
    actual_minutes, note, created_at) VALUES
    (1, 'TASK-2026-0001', 'count', 'Count LOC-1', 'count', 'LOC-1',
     30, 'high', 'done', 1, NULL, '', '',
     '2026-12-20T09:00:00Z', '2026-12-20T09:25:00Z', 25, '',
     '2026-12-19T00:00:00Z');
INSERT INTO counts (id, location_id, status, started_at,
    completed_at, counted_by, note) VALUES
    (1, 1, 'completed', '2026-12-20T09:00:00Z',
     '2026-12-20T09:25:00Z', 'sam', '');
"""


def seed_ops3(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO count_policies (id, code, name, status,
            window_days, a_min_velocity_units, b_min_velocity_units,
            a_frequency_days, b_frequency_days, c_frequency_days,
            tolerance_bps, count_minutes, note, created_by,
            created_at, updated_at, activated_at, retired_at) VALUES
            (1, 'OLD', 'Old policy', 'retired', 90, 1000, 100,
             7, 30, 90, 100, 30, '', 'sam',
             '2025-01-01T00:00:00Z', '2026-01-01T00:00:00Z',
             '2025-01-02T00:00:00Z', '2026-01-01T00:00:00Z'),
            (2, 'MAIN', 'Main policy', 'active', 90, 1000, 100,
             7, 30, 90, 100, 30, '', 'sam',
             '2025-12-01T00:00:00Z', '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z', ''),
            (3, 'NEXT', 'Next policy', 'draft', 60, 2000, 200,
             5, 20, 60, 50, 45, 'tighter', 'lee',
             '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z',
             '', '');
        INSERT INTO count_schedule_items (id, policy_id,
            location_id, abc_class, velocity_units, last_counted_at,
            due_date, status, labour_task_id, count_id, created_at,
            updated_at, completed_at) VALUES
            (1, 2, 1, 'A', 5000, '2026-12-13T09:00:00Z',
             '2026-12-20', 'completed', 1, 1,
             '2026-12-13T00:00:00Z', '2026-12-20T09:25:00Z',
             '2026-12-20T09:25:00Z'),
            (2, 2, 2, 'C', 10, '', '2026-12-28', 'scheduled',
             NULL, NULL, '2026-12-20T00:00:00Z',
             '2026-12-20T00:00:00Z', ''),
            (3, 1, 2, 'B', 500, '', '2025-12-01', 'cancelled',
             NULL, NULL, '2025-11-01T00:00:00Z',
             '2026-01-01T00:00:00Z', '');
        INSERT INTO portal_packs (id, number, customer_id,
            period_start, period_end, content_sha256, file_count,
            total_bytes, opening_balance_cents,
            closing_balance_cents, net_owed_cents, directory,
            generated_by, created_at, updated_at) VALUES
            (1, 'PACK-2026-0001', 1, '2026-11-01', '2026-11-30',
             printf('%064d', 1), 9, 4096, 1000, 2500, 2500,
             '/srv/packs/acme-2026-11', 'sam',
             '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z'),
            (2, 'PACK-2026-0002', 2, '2026-11-01', '2026-11-30',
             printf('%064d', 2), 9, 2048, 0, -500, -500,
             '/srv/packs/beta-2026-11', 'lee',
             '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z');
        INSERT INTO edi_interchanges (id, sender_id, receiver_id,
            control_number, interchange_at, source_name, status,
            transaction_count, segment_count, error_count,
            received_at, applied_at) VALUES
            (1, 'ACME-ERP', 'FROSTLINE', '000000001',
             '2026-12-20T08:00:00Z', 'orders-1.edi', 'partial',
             3, 40, 2, '2026-12-20T08:01:00Z',
             '2026-12-20T09:00:00Z'),
            (2, 'ACME-ERP', 'FROSTLINE', '000000002',
             '2026-12-21T08:00:00Z', 'orders-2.edi', 'rejected',
             1, 12, 1, '2026-12-21T08:01:00Z', ''),
            (3, 'BETA-ERP', 'FROSTLINE', '000000007',
             '2026-12-22T08:00:00Z', 'orders-3.edi', 'applied',
             1, 15, 0, '2026-12-22T08:01:00Z',
             '2026-12-22T09:00:00Z');
        INSERT INTO edi_staged_orders (id, interchange_id,
            transaction_control, order_reference, customer_code,
            requested_ship_at, carrier, note, status, error_count,
            created_order_reference, staged_at, applied_at) VALUES
            (1, 1, '0001', 'ORD-100', 'ACME',
             '2026-12-28T00:00:00Z', 'FASTCOLD', '', 'applied', 0,
             'ORD-100', '2026-12-20T08:01:00Z',
             '2026-12-20T09:00:00Z'),
            (2, 1, '0002', 'ORD-101', 'ACME', '', '', '', 'error',
             2, '', '2026-12-20T08:01:00Z', ''),
            (3, 1, '0003', 'ORD-102', 'ACME', '', '', '',
             'staged', 0, '', '2026-12-20T08:01:00Z', ''),
            (4, 2, '0001', 'ORD-200', 'ACME', '', '', '',
             'staged', 0, '', '2026-12-21T08:01:00Z', ''),
            (5, 3, '0001', 'ORD-300', 'BETA', '', '', '',
             'applied', 0, 'ORD-300', '2026-12-22T08:01:00Z',
             '2026-12-22T09:00:00Z');
        INSERT INTO edi_staged_lines (id, staged_order_id,
            line_number, sku, qty_units, uom) VALUES
            (1, 1, 1, 'SKU-1', 40, 'CA'),
            (2, 1, 2, 'SKU-2', 12, 'CA'),
            (3, 2, 1, 'SKU-9', 5, 'CA'),
            (4, 3, 1, 'SKU-1', 3, 'CA'),
            (5, 4, 1, 'SKU-1', 1, 'CA'),
            (6, 5, 1, 'SKU-7', 9, 'EA');
        INSERT INTO edi_segment_errors (id, interchange_id,
            staged_order_id, segment_index, segment_tag,
            segment_text, message, created_at) VALUES
            (1, 1, 2, 9, 'W01', 'W01*5*CA*SK*SKU-9',
             'unknown sku SKU-9', '2026-12-20T08:01:00Z'),
            (2, 1, 2, 4, 'N1', 'N1*DE*Acme*92*ACME',
             'customer closed', '2026-12-20T08:01:00Z'),
            (3, 2, NULL, 11, 'IEA', 'IEA*1*000000099',
             'envelope control mismatch', '2026-12-21T08:01:00Z');
        INSERT INTO edi_acknowledgements (id, order_reference,
            interchange_id, receiver_id, control_number,
            segment_count, generated_at) VALUES
            (1, 'ORD-300', 3, 'BETA-ERP', '000000101', 12,
             '2026-12-23T10:00:00Z'),
            (2, 'ORD-100', NULL, 'ACME-ERP', '000000102', 10,
             '2026-12-23T11:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v8_round_trip_ops3(conn: sqlite3.Connection) -> None:
    seed_ops3(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["count_policies"] == 3
    assert snapshot["counts"]["count_schedule_items"] == 3
    assert snapshot["counts"]["portal_packs"] == 2
    assert snapshot["counts"]["edi_interchanges"] == 3
    assert snapshot["counts"]["edi_staged_orders"] == 5
    assert snapshot["counts"]["edi_staged_lines"] == 6
    assert snapshot["counts"]["edi_segment_errors"] == 3
    assert snapshot["counts"]["edi_acknowledgements"] == 2
    completed = next(
        row
        for row in snapshot["count_schedule_items"]
        if row["policy_code"] == "MAIN" and row["location_code"] == "LOC-1"
    )
    assert completed["labour_task_number"] == "TASK-2026-0001"
    assert completed["count_started_at"] == "2026-12-20T09:00:00Z"

    fresh = db_module.connect(":memory:")
    try:
        # Counts are not snapshot entities; seed the parents and
        # the satisfying count like claim damage events.
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["count_policies"]["created"] == 3
        assert summary["counts"]["count_schedule_items"]["created"] == 3
        assert summary["counts"]["portal_packs"]["created"] == 2
        assert summary["counts"]["edi_staged_orders"]["created"] == 5
        assert summary["counts"]["edi_acknowledgements"]["created"] == 2
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["count_policies"]["updated"] == 3
        assert converged["counts"]["edi_interchanges"]["updated"] == 3
        assert converged["counts"]["edi_staged_lines"]["updated"] == 6

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["portal_packs"]["skipped"] == 2
        assert skipped["counts"]["edi_segment_errors"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v7_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 7,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["count_policies"]["created"] == 0
    assert summary["counts"]["edi_interchanges"]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def test_snapshot_ops3_count_portal_guards(conn: sqlite3.Connection) -> None:
    seed_ops3(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_policy(document: dict) -> None:
        row = next(r for r in document["count_policies"] if r["code"] == "OLD")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_policy)

    def second_active(document: dict) -> None:
        row = next(r for r in document["count_policies"] if r["code"] == "NEXT")
        row["status"] = "active"
        row["activated_at"] = "2026-12-02T00:00:00Z"

    assert "already active" in rejected(second_active)

    def wrong_class(document: dict) -> None:
        row = next(
            r
            for r in document["count_schedule_items"]
            if r["location_code"] == "LOC-2" and r["policy_code"] == "MAIN"
        )
        row["abc_class"] = "A"

    assert "judges C" in rejected(wrong_class)

    def open_under_retired(document: dict) -> None:
        row = next(r for r in document["count_schedule_items"] if r["policy_code"] == "OLD")
        row["status"] = "scheduled"

    assert "retired" in rejected(open_under_retired)

    def rewrite_pack(document: dict) -> None:
        row = next(r for r in document["portal_packs"] if r["number"] == "PACK-2026-0001")
        row["closing_balance_cents"] = 9999

    assert "registered history" in rejected(rewrite_pack)

    def duplicate_pack(document: dict) -> None:
        row = copy.deepcopy(document["portal_packs"][0])
        row["number"] = "PACK-2026-0099"
        document["portal_packs"].append(row)
        document["counts"]["portal_packs"] += 1

    assert "duplicates" in rejected(duplicate_pack)


def test_snapshot_ops3_edi_guards(conn: sqlite3.Connection) -> None:
    seed_ops3(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_interchange(document: dict) -> None:
        row = next(r for r in document["edi_interchanges"] if r["control_number"] == "000000007")
        row["status"] = "staged"
        row["applied_at"] = ""

    assert "applied" in rejected(revive_interchange)

    def wrong_transaction_count(document: dict) -> None:
        row = next(r for r in document["edi_interchanges"] if r["control_number"] == "000000001")
        row["transaction_count"] = 2

    assert "declares 2 transactions" in rejected(wrong_transaction_count)

    def wrong_error_count(document: dict) -> None:
        row = next(r for r in document["edi_staged_orders"] if r["order_reference"] == "ORD-101")
        row["error_count"] = 1

    assert "declares 1 errors" in rejected(wrong_error_count)

    def rewrite_line(document: dict) -> None:
        row = next(r for r in document["edi_staged_lines"] if r["sku"] == "SKU-7")
        row["qty_units"] = 10

    assert "is applied" in rejected(rewrite_line)

    def rewrite_ack(document: dict) -> None:
        row = next(
            r for r in document["edi_acknowledgements"] if r["control_number"] == "000000101"
        )
        row["segment_count"] = 99

    assert "history" in rejected(rewrite_ack)


def test_snapshot_ops3_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops3(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "edi_acknowledgements",
        "edi_segment_errors",
        "edi_staged_lines",
        "edi_staged_orders",
        "edi_interchanges",
        "portal_packs",
        "count_schedule_items",
        "count_policies",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["count_policies"] == []
    assert exported["edi_interchanges"] == []
    with pytest.raises(ValidationError, match="count_policies"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="count_policies"):
        transfer.export_csv(conn, "count_policies")


def test_ops3_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops3(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "count_policy_multiple_active" not in names
    assert "count_schedule_class_mismatch" not in names
    assert "edi_error_count_mismatch" not in names
    assert "edi_status_incoherent" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["count_policies_alerts"]["status"] == "ok"
    assert checks["portal_alerts"]["status"] == "ok"
    assert checks["edi_alerts"]["status"] == "degraded"  # error order

    for entity in (
        "count_policies",
        "count_schedule_items",
        "portal_packs",
        "edi_interchanges",
        "edi_staged_orders",
        "edi_staged_lines",
        "edi_segment_errors",
        "edi_acknowledgements",
    ):
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "MAIN,Main policy,active" in transfer.export_csv(conn, "count_policies")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE count_policies SET status = 'active',
            activated_at = '2026-12-02T00:00:00Z' WHERE code = 'NEXT';
        UPDATE count_schedule_items SET abc_class = 'A'
            WHERE policy_id = 2 AND location_id = 2;
        UPDATE count_schedule_items SET due_date = '2026-12-01'
            WHERE policy_id = 2 AND location_id = 2;
        DELETE FROM portal_packs WHERE number = 'PACK-2026-0002';
        UPDATE edi_interchanges SET error_count = 9 WHERE id = 1;
        UPDATE edi_interchanges SET status = 'applied' WHERE id = 1;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "count_policy_multiple_active" in names
    assert "count_schedule_class_mismatch" in names
    assert "count_schedule_overdue" in names
    assert "edi_error_count_mismatch" in names
    assert "edi_status_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["count_policies_alerts"]["status"] == "degraded"
    assert checks["portal_alerts"]["status"] == "degraded"
