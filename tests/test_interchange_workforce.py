"""Snapshot v5 completeness: labour, dock, and tempering billing."""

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


def seed_workforce(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO sites (id, code, name, timezone, city, country,
            status, created_at) VALUES
            (1, 'NORTH', 'North depot', 'UTC', '', '', 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO chambers (id, code, name, kind, temp_min_milli,
            temp_max_milli, target_milli, status, created_at, site_id)
            VALUES
            (1, 'BL1', 'Blast cell 1', 'blast', -40000, -30000, -35000,
             'active', '2026-01-01T00:00:00Z', 1);
        INSERT INTO customers (id, code, name, email, phone,
            billing_terms_days, credit_limit_cents, status, created_at)
            VALUES
            (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, unit,
            temp_class, shelf_life_days, weight_grams, status,
            created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 365, 10000,
             'active', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date,
            received_at, status, created_at) VALUES
            (1, 1, 'LOT-1', '2027-06-01', '2026-01-05T08:00:00Z',
             'available', '2026-01-05T08:00:00Z');
        INSERT INTO labour_workers (id, code, name, role,
            hourly_rate_cents, status, note, created_at,
            status_changed_at) VALUES
            (1, 'SAM', 'Sam Picker', 'picker', 1850, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'LEE', 'Lee Loader', 'loader', 1700, 'suspended', '',
             '2026-01-01T00:00:00Z', '2026-12-20T00:00:00Z'),
            (3, 'OLD', 'Old Hand', 'picker', 1600, 'left', '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO labour_shifts (id, worker_id, starts_at, ends_at,
            break_minutes, standard_minutes, overtime_multiplier_bps,
            hourly_rate_cents, note, created_at) VALUES
            (1, 1, '2026-12-26T06:00:00Z', '2026-12-26T14:00:00Z',
             30, 480, 15000, 1850, '', '2026-12-20T00:00:00Z'),
            (2, 2, '2026-12-19T06:00:00Z', '2026-12-19T14:00:00Z',
             30, 480, 15000, 1700, '', '2026-12-15T00:00:00Z'),
            (3, 3, '2026-05-30T06:00:00Z', '2026-05-30T14:00:00Z',
             30, 480, 15000, 1600, '', '2026-05-25T00:00:00Z');
        INSERT INTO labour_tasks (id, number, kind, title,
            reference_kind, reference_code, planned_minutes, priority,
            status, worker_id, shift_id, window_start, window_end,
            started_at, completed_at, actual_minutes, note,
            created_at) VALUES
            (1, 'TASK-2026-0001', 'count', 'Cycle count aisle Q',
             'count', 'CNT-1', 60, 'normal', 'open', NULL, NULL,
             '', '', '', '', NULL, '', '2026-12-01T00:00:00Z'),
            (2, 'TASK-2026-0002', 'pick', 'Pick ORD-1', 'order',
             'ORD-1', 45, 'high', 'assigned', 1, 1,
             '2026-12-26T13:00:00Z', '2026-12-26T14:00:00Z',
             '', '', NULL, '', '2026-12-25T00:00:00Z'),
            (3, 'TASK-2026-0003', 'receive', 'Receive truck',
             'receipt', 'RCV-1', 120, 'normal', 'in_progress', 1, 1,
             '2026-12-26T08:00:00Z', '2026-12-26T12:00:00Z',
             '2026-12-26T08:05:00Z', '', NULL, '',
             '2026-12-25T00:00:00Z'),
            (4, 'TASK-2026-0004', 'inspect', 'Inspect lot', 'manual',
             'MAN-1', 30, 'low', 'done', 2, NULL, '', '',
             '2026-12-19T09:00:00Z', '2026-12-19T09:25:00Z', 25,
             '', '2026-12-18T00:00:00Z'),
            (5, 'TASK-2026-0005', 'other', 'Sweep dock', '', '', 20,
             'low', 'cancelled', 1, NULL, '', '', '', '', NULL, '',
             '2026-12-24T00:00:00Z');
        INSERT INTO dock_doors (id, code, name, site_id, kind, status,
            note, created_at, retired_at) VALUES
            (1, 'DOCK-1', 'Door 1', 1, 'both', 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'DOCK-2', 'Door 2', 1, 'inbound', 'maintenance', '',
             '2026-01-01T00:00:00Z', ''),
            (3, 'DOCK-3', 'Door 3', NULL, 'outbound', 'retired', '',
             '2025-01-01T00:00:00Z', '2026-12-21T00:00:00Z'),
            (4, 'DOCK-4', 'Door 4', 1, 'outbound', 'active', '',
             '2026-01-01T00:00:00Z', '');
        INSERT INTO dock_carriers (id, code, name, contact_name,
            contact_email, contact_phone, status, note, created_at,
            closed_at) VALUES
            (1, 'HAUL', 'Haul Co', 'Jo', 'jo@haul.example', '555-1',
             'active', '', '2026-01-01T00:00:00Z', ''),
            (2, 'SLOW', 'Slow Lines', '', '', '', 'suspended', '',
             '2026-01-01T00:00:00Z', ''),
            (3, 'GONE', 'Gone Freight', '', '', '', 'closed', '',
             '2025-01-01T00:00:00Z', '2026-12-21T00:00:00Z');
        INSERT INTO dock_appointments (id, number, door_id,
            carrier_id, kind, status, window_start, window_end,
            reference_kind, reference_code,
            detention_rate_cents_per_minute, arrived_at,
            loading_started_at, departed_at, closed_at, note,
            created_at) VALUES
            (1, 'APT-2026-0001', 1, 1, 'receive', 'booked',
             '2026-12-27T08:00:00Z', '2026-12-27T10:00:00Z',
             'receipt', 'RCV-9', 85, '', '', '', '', '',
             '2026-12-20T00:00:00Z'),
            (2, 'APT-2026-0002', 1, 1, 'ship', 'checked_in',
             '2026-12-26T10:00:00Z', '2026-12-26T14:00:00Z',
             'order', 'ORD-1', 85, '2026-12-26T10:05:00Z', '', '',
             '', '', '2026-12-20T00:00:00Z'),
            (3, 'APT-2026-0003', 3, 3, 'ship', 'completed',
             '2026-12-20T08:00:00Z', '2026-12-20T10:00:00Z',
             'order', 'ORD-0', 85, '2026-12-20T08:10:00Z',
             '2026-12-20T08:30:00Z', '2026-12-20T10:40:00Z',
             '2026-12-20T10:41:00Z', '', '2026-12-15T00:00:00Z'),
            (4, 'APT-2026-0004', 1, 1, 'receive', 'no_show',
             '2026-12-25T08:00:00Z', '2026-12-25T10:00:00Z',
             '', '', 0, '', '', '', '2026-12-25T11:00:00Z', '',
             '2026-12-20T00:00:00Z'),
            (5, 'APT-2026-0005', 1, 1, 'ship', 'cancelled',
             '2026-12-24T08:00:00Z', '2026-12-24T10:00:00Z',
             '', '', 0, '', '', '', '2026-12-23T00:00:00Z', '',
             '2026-12-20T00:00:00Z'),
            (6, 'APT-2026-0006', 2, 2, 'receive', 'booked',
             '2026-12-28T08:00:00Z', '2026-12-28T10:00:00Z',
             '', '', 50, '', '', '', '', '', '2026-12-20T00:00:00Z'),
            (7, 'APT-2026-0007', 1, 1, 'receive', 'booked',
             '2026-12-26T06:00:00Z', '2026-12-26T08:00:00Z',
             '', '', 85, '', '', '', '', '', '2026-12-20T00:00:00Z'),
            (8, 'APT-2026-0008', 4, 1, 'ship', 'loading',
             '2026-12-26T09:00:00Z', '2026-12-26T13:00:00Z',
             'order', 'ORD-2', 85, '2026-12-26T09:05:00Z',
             '2026-12-26T09:30:00Z', '', '', '',
             '2026-12-20T00:00:00Z');
        INSERT INTO tempering_jobs (id, number, kind, chamber_id,
            customer_id, status, target_core_milli, tolerance_milli,
            planned_minutes, rate_cents_per_unit_hour,
            scheduled_start_at, scheduled_end_at, started_at,
            finished_at, achieved_core_milli, charge_cents,
            failure_reason, note, created_by, created_at) VALUES
            (1, 'JOB-2026-0001', 'blast_freeze', 1, 1, 'completed',
             -35000, 0, 120, 100, '2026-12-20T00:00:00Z',
             '2026-12-20T02:00:00Z', '2026-12-20T00:05:00Z',
             '2026-12-20T01:35:00Z', -36000, 2000, '', '', 'sam',
             '2026-12-19T00:00:00Z'),
            (2, 'JOB-2026-0002', 'blast_freeze', 1, 1, 'completed',
             -35000, 0, 120, 100, '2026-11-01T00:00:00Z',
             '2026-11-01T02:00:00Z', '2026-11-01T00:05:00Z',
             '2026-11-01T01:35:00Z', -36000, 1500, '', '', 'sam',
             '2026-10-31T00:00:00Z');
        INSERT INTO tempering_job_lines (id, job_id, lot_id, units,
            quality_hold, lot_quarantined) VALUES
            (1, 1, 1, 10, 0, 0),
            (2, 2, 1, 5, 0, 0);
        INSERT INTO invoices (id, customer_id, number, status,
            period_start, period_end, issued_at, due_at,
            subtotal_cents, tax_cents, total_cents, paid_cents,
            created_at) VALUES
            (1, 1, 'INV-2026-0000', 'void', '2026-12-01',
             '2026-12-31', '', '', 2000, 0, 2000, 0,
             '2026-12-21T00:00:00Z'),
            (2, 1, 'INV-2026-0001', 'issued', '2026-12-01',
             '2026-12-31', '2026-12-22T00:00:00Z',
             '2027-01-21T00:00:00Z', 2000, 0, 2000, 0,
             '2026-12-22T00:00:00Z'),
            (3, 1, 'INV-2026-0002', 'draft', '2026-12-01',
             '2026-12-31', '', '', 2000, 0, 2000, 0,
             '2026-12-23T00:00:00Z');
        INSERT INTO invoice_lines (id, invoice_id, kind, description,
            qty_units, unit_cents, amount_cents) VALUES
            (1, 1, 'tempering', 'Blast-freeze job JOB-2026-0001',
             1, 2000, 2000),
            (2, 2, 'tempering', 'Blast-freeze job JOB-2026-0001',
             1, 2000, 2000),
            (3, 3, 'tempering', 'Blast-freeze job JOB-2026-0001',
             1, 2000, 2000);
        INSERT INTO tempering_job_billing (id, job_id, invoice_id,
            charge_cents, billed_at, billed_by, released_at,
            released_by, release_reason) VALUES
            (1, 1, 1, 2000, '2026-12-21T00:00:00Z', 'sam',
             '2026-12-22T00:00:00Z', 'lee', 'invoice voided'),
            (2, 1, 2, 2000, '2026-12-22T01:00:00Z', 'sam',
             '', '', '');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def seed_invoices(conn: sqlite3.Connection) -> None:
    """Invoices are not snapshot entities; seed them like orders."""
    conn.executescript(
        """
        INSERT INTO customers (id, code, name, email, phone,
            billing_terms_days, credit_limit_cents, status, created_at)
            VALUES (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO invoices (id, customer_id, number, status,
            period_start, period_end, issued_at, due_at,
            subtotal_cents, tax_cents, total_cents, paid_cents,
            created_at) VALUES
            (1, 1, 'INV-2026-0000', 'void', '2026-12-01',
             '2026-12-31', '', '', 2000, 0, 2000, 0,
             '2026-12-21T00:00:00Z'),
            (2, 1, 'INV-2026-0001', 'issued', '2026-12-01',
             '2026-12-31', '2026-12-22T00:00:00Z',
             '2027-01-21T00:00:00Z', 2000, 0, 2000, 0,
             '2026-12-22T00:00:00Z');
        INSERT INTO invoice_lines (id, invoice_id, kind, description,
            qty_units, unit_cents, amount_cents) VALUES
            (1, 1, 'tempering', 'Blast-freeze job JOB-2026-0001',
             1, 2000, 2000),
            (2, 2, 'tempering', 'Blast-freeze job JOB-2026-0001',
             1, 2000, 2000);
        """
    )
    conn.commit()


def test_snapshot_v5_round_trip_workforce(conn: sqlite3.Connection) -> None:
    seed_workforce(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["labour_workers"] == 3
    assert snapshot["counts"]["labour_shifts"] == 3
    assert snapshot["counts"]["labour_tasks"] == 5
    assert snapshot["counts"]["dock_doors"] == 4
    assert snapshot["counts"]["dock_carriers"] == 3
    assert snapshot["counts"]["dock_appointments"] == 8
    assert snapshot["counts"]["tempering_job_billing"] == 2
    task = next(t for t in snapshot["labour_tasks"] if t["number"] == "TASK-2026-0002")
    assert task["worker_code"] == "SAM"
    assert task["shift_worker_code"] == "SAM"
    assert task["shift_starts_at"] == "2026-12-26T06:00:00Z"
    link = snapshot["tempering_job_billing"][0]
    assert link["invoice_number"] == "INV-2026-0000"
    assert link["release_reason"] == "invoice voided"

    fresh = db_module.connect(":memory:")
    try:
        seed_invoices(fresh)
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["labour_shifts"]["created"] == 3
        assert summary["counts"]["dock_appointments"]["created"] == 8
        assert summary["counts"]["tempering_job_billing"]["created"] == 2
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["labour_workers"]["updated"] == 3
        assert converged["counts"]["tempering_job_billing"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["counts"]["dock_appointments"]["skipped"] == 8
    finally:
        fresh.close()


def test_snapshot_v4_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 4,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["labour_workers"]["created"] == 0
    assert summary["counts"]["dock_appointments"]["created"] == 0
    assert summary["counts"]["tempering_job_billing"]["created"] == 0


def test_snapshot_workforce_terminal_and_history_guards(
    conn: sqlite3.Connection,
) -> None:
    seed_workforce(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(snapshot)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def revive_worker(document: dict) -> None:
        row = next(r for r in document["labour_workers"] if r["code"] == "OLD")
        row["status"] = "active"
        row["status_changed_at"] = ""

    assert "left" in rejected(revive_worker)

    def rewrite_shift(document: dict) -> None:
        document["labour_shifts"][0]["hourly_rate_cents"] = 9999

    assert "history" in rejected(rewrite_shift)

    def revive_task(document: dict) -> None:
        row = next(r for r in document["labour_tasks"] if r["number"] == "TASK-2026-0004")
        row["status"] = "assigned"
        row["started_at"] = ""
        row["completed_at"] = ""
        row["actual_minutes"] = None

    assert "done" in rejected(revive_task)

    def revive_door(document: dict) -> None:
        row = next(r for r in document["dock_doors"] if r["code"] == "DOCK-3")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_door)

    def revive_carrier(document: dict) -> None:
        row = next(r for r in document["dock_carriers"] if r["code"] == "GONE")
        row["status"] = "active"
        row["closed_at"] = ""

    assert "closed" in rejected(revive_carrier)

    def revive_appointment(document: dict) -> None:
        row = next(r for r in document["dock_appointments"] if r["number"] == "APT-2026-0003")
        row["status"] = "booked"
        row["arrived_at"] = ""
        row["loading_started_at"] = ""
        row["departed_at"] = ""
        row["closed_at"] = ""

    assert "completed" in rejected(revive_appointment)

    def rewrite_link(document: dict) -> None:
        document["tempering_job_billing"][0]["release_reason"] = "rewritten"

    assert "history" in rejected(rewrite_link)

    def unrelease_link(document: dict) -> None:
        row = document["tempering_job_billing"][0]
        row["released_at"] = ""
        row["released_by"] = ""
        row["release_reason"] = ""

    assert "active billing link" in rejected(unrelease_link)


def test_snapshot_labour_validation(conn: sqlite3.Connection) -> None:
    seed_workforce(conn)
    base = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(base)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def overlapping_shift(document: dict) -> None:
        row = copy.deepcopy(next(r for r in document["labour_shifts"] if r["worker_code"] == "SAM"))
        row["starts_at"] = "2026-12-26T10:00:00Z"
        row["ends_at"] = "2026-12-26T18:00:00Z"
        document["labour_shifts"].append(row)
        document["counts"]["labour_shifts"] += 1

    assert "overlapping" in rejected(overlapping_shift)

    def shift_for_departed(document: dict) -> None:
        row = copy.deepcopy(next(r for r in document["labour_shifts"] if r["worker_code"] == "SAM"))
        row["worker_code"] = "OLD"
        row["starts_at"] = "2026-12-27T06:00:00Z"
        row["ends_at"] = "2026-12-27T14:00:00Z"
        document["labour_shifts"].append(row)
        document["counts"]["labour_shifts"] += 1

    assert "left" in rejected(shift_for_departed)

    def break_swallows_shift(document: dict) -> None:
        row = next(r for r in document["labour_shifts"] if r["worker_code"] == "SAM")
        row["break_minutes"] = 480

    assert "break" in rejected(break_swallows_shift)

    def second_in_progress(document: dict) -> None:
        row = next(r for r in document["labour_tasks"] if r["number"] == "TASK-2026-0002")
        row["status"] = "in_progress"
        row["started_at"] = "2026-12-26T11:00:00Z"

    assert "in progress" in rejected(second_in_progress)

    def done_without_actual(document: dict) -> None:
        row = next(r for r in document["labour_tasks"] if r["number"] == "TASK-2026-0004")
        row["actual_minutes"] = None

    assert "done" in rejected(done_without_actual)

    def shift_of_another_worker(document: dict) -> None:
        row = next(r for r in document["labour_tasks"] if r["number"] == "TASK-2026-0002")
        row["shift_worker_code"] = "LEE"
        row["shift_starts_at"] = "2026-12-19T06:00:00Z"

    assert "shift of worker" in rejected(shift_of_another_worker)


def test_snapshot_dock_and_billing_validation(conn: sqlite3.Connection) -> None:
    seed_workforce(conn)
    base = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(base)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def overlapping_appointment(document: dict) -> None:
        row = copy.deepcopy(document["dock_appointments"][0])
        row["number"] = "APT-2026-0099"
        row["window_start"] = "2026-12-26T11:00:00Z"
        row["window_end"] = "2026-12-26T12:00:00Z"
        document["dock_appointments"].append(row)
        document["counts"]["dock_appointments"] += 1

    assert "already booked" in rejected(overlapping_appointment)

    def ship_on_inbound_door(document: dict) -> None:
        row = copy.deepcopy(document["dock_appointments"][0])
        row["number"] = "APT-2026-0098"
        row["door_code"] = "DOCK-2"
        row["kind"] = "ship"
        row["window_start"] = "2026-12-29T08:00:00Z"
        row["window_end"] = "2026-12-29T10:00:00Z"
        document["dock_appointments"].append(row)
        document["counts"]["dock_appointments"] += 1

    assert "cannot take" in rejected(ship_on_inbound_door)

    def completed_without_departure(document: dict) -> None:
        row = next(r for r in document["dock_appointments"] if r["number"] == "APT-2026-0003")
        row["departed_at"] = ""

    assert "completed" in rejected(completed_without_departure)

    def link_missing_invoice(document: dict) -> None:
        document["tempering_job_billing"][1]["invoice_number"] = "INV-404"

    assert "INV-404" in rejected(link_missing_invoice)

    def link_wrong_charge(document: dict) -> None:
        document["tempering_job_billing"][1]["charge_cents"] = 2001

    assert "exact charge" in rejected(link_wrong_charge)

    def second_active_link(document: dict) -> None:
        row = copy.deepcopy(document["tempering_job_billing"][1])
        row["invoice_number"] = "INV-2026-0002"
        document["tempering_job_billing"].append(row)
        document["counts"]["tempering_job_billing"] += 1

    assert "active billing link" in rejected(second_active_link)


def test_snapshot_missing_workforce_tables_typed_error(
    conn: sqlite3.Connection,
) -> None:
    seed_workforce(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.executescript(
        "DROP TABLE tempering_job_billing;"
        "DROP TABLE dock_appointments;"
        "DROP TABLE dock_carriers;"
        "DROP TABLE dock_doors;"
        "DROP TABLE labour_tasks;"
        "DROP TABLE labour_shifts;"
        "DROP TABLE labour_workers;"
    )
    exported = interchange.export_snapshot(conn)
    assert exported["labour_workers"] == []
    assert exported["dock_appointments"] == []
    assert exported["tempering_job_billing"] == []
    with pytest.raises(ValidationError, match="no labour_workers table"):
        interchange.import_snapshot(conn, snapshot)


def test_doctor_and_health_workforce_findings(conn: sqlite3.Connection) -> None:
    seed_workforce(conn)
    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "labour_task_open_stale" in checks
    assert "dock_no_show_overdue" in checks
    assert "tempering_job_unbilled_stale" in checks
    assert "labour_shift_overlap" not in checks
    assert "dock_appointment_overlap" not in checks
    assert "tempering_billing_link_mismatch" not in checks
    assert "tempering_billing_void_link_active" not in checks

    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["labour_alerts"]["status"] == "degraded"
    assert by_name["dock_alerts"]["status"] == "degraded"
    assert by_name["tempering_billing_alerts"]["status"] == "degraded"
    assert by_name["tempering_billing_alerts"]["unbilled_stale_jobs"] == 1

    conn.executescript(
        "INSERT INTO labour_shifts (worker_id, starts_at, ends_at, "
        "break_minutes, standard_minutes, overtime_multiplier_bps, "
        "hourly_rate_cents, note, created_at) VALUES "
        "(1, '2026-12-26T10:00:00Z', '2026-12-26T18:00:00Z', 0, "
        "480, 15000, 1850, '', '2026-12-26T00:00:00Z');"
        "UPDATE labour_tasks SET status = 'in_progress', "
        "started_at = '2026-12-26T11:00:00Z' WHERE id = 2;"
        "INSERT INTO dock_appointments (number, door_id, carrier_id, "
        "kind, status, window_start, window_end, reference_kind, "
        "reference_code, detention_rate_cents_per_minute, arrived_at, "
        "loading_started_at, departed_at, closed_at, note, "
        "created_at) VALUES ('APT-2026-0099', 1, 1, 'ship', "
        "'booked', '2026-12-26T11:00:00Z', '2026-12-26T12:00:00Z', "
        "'', '', 0, '', '', '', '', '', '2026-12-26T00:00:00Z');"
        "UPDATE tempering_job_billing SET charge_cents = 999 "
        "WHERE id = 2;"
        "UPDATE invoices SET status = 'void' WHERE id = 2;"
    )
    conn.commit()
    checks = {f["check"] for f in backup_module.doctor(conn, now=NOW)["findings"]}
    assert "labour_shift_overlap" in checks
    assert "labour_multiple_in_progress" in checks
    assert "dock_appointment_overlap" in checks
    assert "tempering_billing_link_mismatch" in checks
    assert "tempering_billing_line_missing" in checks
    assert "tempering_billing_void_link_active" in checks


def test_csv_export_workforce_entities(conn: sqlite3.Connection) -> None:
    seed_workforce(conn)
    workers = transfer.export_csv(conn, "labour_workers").splitlines()
    assert workers[0].startswith("code,name,role,hourly_rate_cents")
    assert any(line.startswith("SAM,Sam Picker,picker,1850,active") for line in workers)
    shifts = transfer.export_csv(conn, "labour_shifts").splitlines()
    assert shifts[0].startswith("worker_code,starts_at,ends_at")
    assert any(line.startswith("SAM,2026-12-26T06:00:00Z") for line in shifts)
    tasks = transfer.export_csv(conn, "labour_tasks").splitlines()
    assert tasks[0].startswith("number,kind,title,reference_kind")
    assert any(line.startswith("TASK-2026-0002,pick,Pick ORD-1") for line in tasks)
    doors = transfer.export_csv(conn, "dock_doors").splitlines()
    assert doors[0].startswith("code,name,site_code,kind,status")
    assert any(line.startswith("DOCK-1,Door 1,NORTH,both,active") for line in doors)
    carriers = transfer.export_csv(conn, "dock_carriers").splitlines()
    assert carriers[0].startswith("code,name,contact_name")
    assert any(line.startswith("HAUL,Haul Co,Jo,jo@haul.example") for line in carriers)
    appointments = transfer.export_csv(conn, "dock_appointments").splitlines()
    assert appointments[0].startswith("number,door_code,carrier_code")
    assert any(line.startswith("APT-2026-0003,DOCK-3,GONE,ship,completed") for line in appointments)
    billing = transfer.export_csv(conn, "tempering_billing").splitlines()
    assert billing[0].startswith("job_number,invoice_number,charge_cents")
    assert any(line.startswith("JOB-2026-0001,INV-2026-0001,2000") for line in billing)


def test_csv_export_missing_workforce_tables_typed_error(
    conn: sqlite3.Connection,
) -> None:
    conn.executescript(
        "DROP TABLE tempering_job_billing;"
        "DROP TABLE dock_appointments;"
        "DROP TABLE dock_carriers;"
        "DROP TABLE dock_doors;"
        "DROP TABLE labour_tasks;"
        "DROP TABLE labour_shifts;"
        "DROP TABLE labour_workers;"
    )
    with pytest.raises(ValidationError, match="no labour_workers table"):
        transfer.export_csv(conn, "labour_workers")
    with pytest.raises(ValidationError, match="no dock_appointments, dock_doors"):
        transfer.export_csv(conn, "dock_appointments")
    with pytest.raises(ValidationError, match="no tempering_job_billing"):
        transfer.export_csv(conn, "tempering_billing")
