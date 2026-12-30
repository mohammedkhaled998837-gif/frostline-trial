"""Snapshot v4 completeness: returns, pallets, and tempering."""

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


def seed_ops(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO chambers (id, code, name, kind, temp_min_milli,
            temp_max_milli, target_milli, status, created_at, site_id) VALUES
            (1, 'BL1', 'Blast cell 1', 'blast', -40000, -30000, -35000,
             'active', '2026-01-01T00:00:00Z', NULL),
            (2, 'CH1', 'Chiller 1', 'chiller', 0, 5000, 2000,
             'active', '2026-01-01T00:00:00Z', NULL),
            (3, 'BL2', 'Blast cell 2', 'blast', -40000, -30000, -35000,
             'decommissioned', '2026-01-01T00:00:00Z', NULL);
        INSERT INTO locations (id, chamber_id, code, aisle, rack, level,
            position, kind, capacity_units, status, created_at) VALUES
            (1, 1, 'BL1-Q1', 'Q', '01', '1', '', 'quarantine', 100,
             'active', '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, email, phone,
            billing_terms_days, credit_limit_cents, status, created_at) VALUES
            (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
             '2026-01-01T00:00:00Z'),
            (2, 'OLDCO', 'Old Co', '', '', 30, 0, 'closed',
             '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
            shelf_life_days, weight_grams, status, created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 365, 10000,
             'active', '2026-01-01T00:00:00Z'),
            (2, 1, 'CORN', 'Frozen corn', 'case', 'frozen', 365, 10000,
             'active', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at,
            status, created_at) VALUES
            (1, 1, 'LOT-1', '2027-06-01', '2026-01-05T08:00:00Z',
             'available', '2026-01-05T08:00:00Z'),
            (2, 2, 'LOT-2', '2027-06-01', '2026-01-05T08:00:00Z',
             'quarantine', '2026-01-05T08:00:00Z'),
            (3, 1, 'RMA-2026-0001-L1', '', '2026-12-10T08:00:00Z',
             'quarantine', '2026-12-10T08:00:00Z'),
            (4, 1, 'RMA-2026-0001-L1-RST', '2027-01-01',
             '2026-12-11T08:00:00Z', 'available', '2026-12-11T08:00:00Z');
        INSERT INTO orders (id, customer_id, reference, status,
            requested_ship_at, shipped_at, carrier, tracking, priority,
            note, created_at) VALUES
            (1, 1, 'ORD-1', 'shipped', '', '2026-12-01T00:00:00Z', '', '',
             0, '', '2026-11-30T00:00:00Z');
        INSERT INTO return_authorizations (id, number, customer_id,
            order_id, status, reason, restock_fee_bp,
            suggested_credit_cents, credit_note_number, note,
            authorized_at, received_at, inspected_at, closed_at,
            cancelled_at, created_at, updated_at) VALUES
            (1, 'RMA-2026-0001', 1, 1, 'closed', 'damaged cases', 500,
             7600, 'CN-1', '', '2026-12-08T00:00:00Z',
             '2026-12-10T08:00:00Z', '2026-12-11T08:00:00Z',
             '2026-12-12T00:00:00Z', '', '2026-12-08T00:00:00Z',
             '2026-12-12T00:00:00Z'),
            (2, 'RMA-2026-0002', 2, NULL, 'authorized', 'recall', 0, 0,
             '', '', '2026-10-01T00:00:00Z', '', '', '', '',
             '2026-10-01T00:00:00Z', '2026-10-01T00:00:00Z'),
            (3, 'RMA-2026-0003', 1, NULL, 'received', 'short dated', 0, 0,
             '', '', '2026-12-24T00:00:00Z', '2026-12-25T08:00:00Z', '',
             '', '', '2026-12-24T00:00:00Z', '2026-12-25T08:00:00Z');
        INSERT INTO return_lines (id, return_id, product_id, expected_qty,
            received_qty, restocked_qty, quarantined_qty, disposed_qty,
            unit_value_cents, lot_id, restock_lot_id, location_id,
            expiry_date, disposition_note) VALUES
            (1, 1, 1, 10, 10, 8, 1, 1, 1000, 3, 4, 1, '2027-01-01',
             'one crushed'),
            (2, 3, 2, 5, 3, 0, 0, 0, 800, NULL, NULL, NULL, '', '');
        INSERT INTO pallet_types (id, code, name, deposit_cents,
            exchangeable, status, note, created_at, retired_at) VALUES
            (1, 'EUR', 'Euro pallet', 1500, 1, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'OW', 'One-way pallet', 0, 0, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (3, 'OLD', 'Old pool pallet', 1000, 1, 'retired', '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO pallet_movements (id, pallet_type_id, kind, qty,
            customer_id, reference_kind, reference_code, reason, note,
            actor, occurred_at, created_at) VALUES
            (1, 1, 'received_in', 100, NULL, '', '', '', '', 'sam',
             '2026-01-05T00:00:00Z', '2026-01-05T01:00:00Z'),
            (2, 1, 'received_in', 10, NULL, 'manual', 'REF-X', '', '',
             'sam', '2026-01-06T00:00:00Z', '2026-01-06T01:00:00Z'),
            (3, 1, 'received_in', 10, NULL, 'manual', 'REF-X', '', '',
             'sam', '2026-01-06T00:00:00Z', '2026-01-06T01:00:00Z'),
            (4, 1, 'shipped_out', 40, 1, 'order', 'ORD-1', '', '', 'sam',
             '2026-02-01T00:00:00Z', '2026-02-01T01:00:00Z'),
            (5, 1, 'returned', 25, 1, '', '', '', '', 'lee',
             '2026-03-01T00:00:00Z', '2026-03-01T01:00:00Z'),
            (6, 1, 'damaged', 5, NULL, '', '', 'forklift', '', 'lee',
             '2026-03-02T00:00:00Z', '2026-03-02T01:00:00Z'),
            (7, 1, 'repaired', 3, NULL, '', '', '', '', 'lee',
             '2026-03-03T00:00:00Z', '2026-03-03T01:00:00Z'),
            (8, 1, 'lost', 2, 1, '', '', 'missing', '', 'sam',
             '2026-03-04T00:00:00Z', '2026-03-04T01:00:00Z'),
            (9, 2, 'received_in', 50, NULL, '', '', '', '', 'sam',
             '2026-01-05T00:00:00Z', '2026-01-05T01:00:00Z'),
            (10, 2, 'shipped_out', 20, NULL, '', '', '', '', 'sam',
             '2026-02-01T00:00:00Z', '2026-02-01T01:00:00Z'),
            (11, 3, 'received_in', 10, NULL, '', '', '', '', 'sam',
             '2026-05-01T00:00:00Z', '2026-05-01T01:00:00Z'),
            (12, 3, 'shipped_out', 4, 2, '', '', '', '', 'sam',
             '2026-05-02T00:00:00Z', '2026-05-02T01:00:00Z');
        INSERT INTO tempering_chamber_limits (chamber_id,
            max_concurrent_jobs, updated_by, updated_at) VALUES
            (1, 2, 'sam', '2026-01-01T00:00:00Z');
        INSERT INTO tempering_jobs (id, number, kind, chamber_id,
            customer_id, status, target_core_milli, tolerance_milli,
            planned_minutes, rate_cents_per_unit_hour, scheduled_start_at,
            scheduled_end_at, started_at, finished_at,
            achieved_core_milli, charge_cents, failure_reason, note,
            created_by, created_at) VALUES
            (1, 'JOB-2026-0001', 'blast_freeze', 1, 1, 'completed',
             -35000, 0, 120, 100, '2026-12-20T00:00:00Z',
             '2026-12-20T02:00:00Z', '2026-12-20T00:05:00Z',
             '2026-12-20T01:35:00Z', -36000, 2000, '', '', 'sam',
             '2026-12-19T00:00:00Z'),
            (2, 'JOB-2026-0002', 'temper', 2, 1, 'failed', 2000, 2000,
             60, 100, '2026-12-21T00:00:00Z', '2026-12-21T01:00:00Z',
             '2026-12-21T00:05:00Z', '2026-12-21T01:00:00Z', 6000, 0,
             'core too warm', '', 'sam', '2026-12-20T00:00:00Z'),
            (3, 'JOB-2026-0003', 'blast_freeze', 3, 1, 'scheduled',
             -35000, 0, 120, 100, '2026-12-28T00:00:00Z',
             '2026-12-28T02:00:00Z', '', '', NULL, NULL, '', '', 'sam',
             '2026-12-26T00:00:00Z'),
            (4, 'JOB-2026-0004', 'temper', 2, 1, 'running', 2000, 2000,
             60, 100, '2026-12-26T08:00:00Z', '2026-12-26T09:00:00Z',
             '2026-12-26T08:05:00Z', '', NULL, NULL, '', '', 'lee',
             '2026-12-25T00:00:00Z');
        INSERT INTO tempering_job_lines (id, job_id, lot_id, units,
            quality_hold, lot_quarantined) VALUES
            (1, 1, 1, 10, 0, 0),
            (2, 2, 2, 5, 1, 1),
            (3, 3, 1, 5, 0, 0),
            (4, 4, 1, 5, 0, 0);
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v4_round_trip_ops(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["return_authorizations"] == 3
    assert snapshot["counts"]["return_lines"] == 2
    assert snapshot["counts"]["pallet_types"] == 3
    assert snapshot["counts"]["pallet_movements"] == 12
    assert snapshot["counts"]["tempering_chamber_limits"] == 1
    assert snapshot["counts"]["tempering_jobs"] == 4
    assert snapshot["counts"]["tempering_job_lines"] == 4
    rma = next(r for r in snapshot["return_authorizations"] if r["number"] == "RMA-2026-0001")
    assert rma["order_reference"] == "ORD-1"
    assert rma["credit_note_number"] == "CN-1"

    fresh = db_module.connect(":memory:")
    try:
        # Orders are not snapshot entities: the RMA order link needs
        # the order to exist for the same customer in the target.
        fresh.execute(
            "INSERT INTO customers (id, code, name, email, phone, "
            "billing_terms_days, credit_limit_cents, status, created_at) "
            "VALUES (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active', "
            "'2026-01-01T00:00:00Z')"
        )
        fresh.execute(
            "INSERT INTO orders (id, customer_id, reference, status, "
            "requested_ship_at, shipped_at, carrier, tracking, priority, "
            "note, created_at) VALUES (1, 1, 'ORD-1', 'shipped', '', "
            "'2026-12-01T00:00:00Z', '', '', 0, '', '2026-11-30T00:00:00Z')"
        )
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["pallet_movements"]["created"] == 12
        assert summary["counts"]["tempering_jobs"]["created"] == 4
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["return_authorizations"]["updated"] == 3
        assert converged["counts"]["pallet_movements"]["updated"] == 12

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["counts"]["tempering_jobs"]["skipped"] == 4
    finally:
        fresh.close()


def test_snapshot_v3_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 3,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["return_authorizations"]["created"] == 0
    assert summary["counts"]["pallet_movements"]["created"] == 0
    assert summary["counts"]["tempering_jobs"]["created"] == 0


def test_snapshot_ops_terminal_and_child_guards(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(snapshot)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def revive_rma(document: dict) -> None:
        row = document["return_authorizations"][0]
        row["status"] = "received"
        row["closed_at"] = ""

    assert "closed" in rejected(revive_rma)

    def line_under_closed_rma(document: dict) -> None:
        document["return_lines"].append(
            {
                "return_number": "RMA-2026-0001",
                "customer_code": "ACME",
                "sku": "CORN",
                "expected_qty": 1,
                "received_qty": 0,
                "restocked_qty": 0,
                "quarantined_qty": 0,
                "disposed_qty": 0,
                "unit_value_cents": 0,
                "lot_code": "",
                "restock_lot_code": "",
                "location_code": "",
                "expiry_date": "",
                "disposition_note": "",
            }
        )
        document["counts"]["return_lines"] += 1

    assert "closed" in rejected(line_under_closed_rma)

    def movement_on_retired_type(document: dict) -> None:
        document["pallet_movements"].append(
            {
                "pallet_type_code": "OLD",
                "kind": "received_in",
                "qty": 1,
                "customer_code": "",
                "reference_kind": "",
                "reference_code": "",
                "reason": "",
                "note": "",
                "actor": "sam",
                "occurred_at": "2026-12-01T00:00:00Z",
                "created_at": "2026-12-01T01:00:00Z",
            }
        )
        document["counts"]["pallet_movements"] += 1

    assert "retired" in rejected(movement_on_retired_type)

    def edit_movement(document: dict) -> None:
        document["pallet_movements"][0]["note"] = "rewritten"

    assert "append-only" in rejected(edit_movement)

    def revive_job(document: dict) -> None:
        row = document["tempering_jobs"][0]
        row["status"] = "running"
        row["finished_at"] = ""
        row["achieved_core_milli"] = None
        row["charge_cents"] = None

    assert "completed" in rejected(revive_job)

    def line_under_completed_job(document: dict) -> None:
        document["tempering_job_lines"].append(
            {
                "job_number": "JOB-2026-0001",
                "customer_code": "ACME",
                "sku": "CORN",
                "lot_code": "LOT-2",
                "units": 1,
                "quality_hold": 0,
                "lot_quarantined": 0,
            }
        )
        document["counts"]["tempering_job_lines"] += 1

    assert "completed" in rejected(line_under_completed_job)

    def job_in_dead_chamber(document: dict) -> None:
        row = copy.deepcopy(document["tempering_jobs"][2])
        row["number"] = "JOB-2026-0099"
        document["tempering_jobs"].append(row)
        document["counts"]["tempering_jobs"] += 1

    assert "decommissioned" in rejected(job_in_dead_chamber)


def test_snapshot_ops_validation(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    base = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        document = copy.deepcopy(base)
        mutate(document)
        summary = interchange.import_snapshot(conn, document, on_conflict="update")
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])

    def over_dispositioned(document: dict) -> None:
        document["return_lines"][0]["restocked_qty"] = 11

    assert "exceeds" in rejected(over_dispositioned)

    def closed_without_stamp(document: dict) -> None:
        document["return_authorizations"][0]["closed_at"] = ""

    assert "closed_at" in rejected(closed_without_stamp)

    def missing_order(document: dict) -> None:
        document["return_authorizations"][0]["order_reference"] = "ORD-404"

    assert "ORD-404" in rejected(missing_order)

    def deposit_on_one_way(document: dict) -> None:
        row = next(r for r in document["pallet_types"] if r["code"] == "OW")
        row["deposit_cents"] = 500

    assert "deposit" in rejected(deposit_on_one_way)

    def returned_one_way(document: dict) -> None:
        document["pallet_movements"].append(
            {
                "pallet_type_code": "OW",
                "kind": "returned",
                "qty": 1,
                "customer_code": "",
                "reference_kind": "",
                "reference_code": "",
                "reason": "",
                "note": "",
                "actor": "sam",
                "occurred_at": "2026-12-01T00:00:00Z",
                "created_at": "2026-12-01T01:00:00Z",
            }
        )
        document["counts"]["pallet_movements"] += 1

    assert "non-exchangeable" in rejected(returned_one_way)

    def negative_stock(document: dict) -> None:
        document["pallet_movements"].append(
            {
                "pallet_type_code": "EUR",
                "kind": "shipped_out",
                "qty": 9999,
                "customer_code": "ACME",
                "reference_kind": "",
                "reference_code": "",
                "reason": "",
                "note": "",
                "actor": "sam",
                "occurred_at": "2026-12-02T00:00:00Z",
                "created_at": "2026-12-02T01:00:00Z",
            }
        )
        document["counts"]["pallet_movements"] += 1

    assert "negative stock" in rejected(negative_stock)

    def completed_miss(document: dict) -> None:
        document["tempering_jobs"][0]["achieved_core_milli"] = -20000

    assert "miss" in rejected(completed_miss)

    def temper_outside_band(document: dict) -> None:
        row = document["tempering_jobs"][1]
        row["target_core_milli"] = 9000

    assert "outside" in rejected(temper_outside_band)

    def window_mismatch(document: dict) -> None:
        document["tempering_jobs"][0]["scheduled_end_at"] = "2026-12-20T03:00:00Z"

    assert "planned" in rejected(window_mismatch)

    def new_rma_closed_customer(document: dict) -> None:
        row = copy.deepcopy(document["return_authorizations"][1])
        row["number"] = "RMA-2026-0099"
        document["return_authorizations"].append(row)
        document["counts"]["return_authorizations"] += 1

    assert "closed" in rejected(new_rma_closed_customer)


def test_snapshot_missing_ops_tables_typed_error(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.executescript(
        "DROP TABLE tempering_job_lines;"
        "DROP TABLE tempering_jobs;"
        "DROP TABLE tempering_chamber_limits;"
        "DROP TABLE pallet_movements;"
        "DROP TABLE pallet_types;"
        "DROP TABLE return_lines;"
        "DROP TABLE return_authorizations;"
    )
    exported = interchange.export_snapshot(conn)
    assert exported["return_authorizations"] == []
    assert exported["pallet_movements"] == []
    assert exported["tempering_jobs"] == []
    with pytest.raises(ValidationError, match="no return_authorizations table"):
        interchange.import_snapshot(conn, snapshot)


def test_doctor_and_health_ops_findings(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "return_open_stale" in checks
    assert "open_return_for_closed_customer" in checks
    assert "tempering_job_overdue" in checks
    assert "tempering_open_job_dead_chamber" in checks
    assert "pallet_stock_negative" not in checks
    assert "tempering_completed_target_missed" not in checks
    assert "closed_return_awaiting_inspection" not in checks

    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["returns_alerts"]["status"] == "degraded"
    assert by_name["pallets_alerts"]["status"] == "ok"
    assert by_name["tempering_alerts"]["status"] == "degraded"

    conn.executescript(
        "INSERT INTO pallet_movements (pallet_type_id, kind, qty, "
        "customer_id, reference_kind, reference_code, reason, note, "
        "actor, occurred_at, created_at) VALUES "
        "(1, 'shipped_out', 9999, 1, '', '', '', '', 'sam', "
        "'2026-12-03T00:00:00Z', '2026-12-03T01:00:00Z'),"
        "(3, 'received_in', 1, NULL, '', '', '', '', 'sam', "
        "'2026-12-03T00:00:00Z', '2026-12-03T01:00:00Z');"
        "UPDATE tempering_jobs SET achieved_core_milli = -20000 WHERE id = 1;"
        "UPDATE tempering_job_lines SET quality_hold = 0 WHERE id = 2;"
    )
    conn.commit()
    checks = {f["check"] for f in backup_module.doctor(conn, now=NOW)["findings"]}
    assert "pallet_stock_negative" in checks
    assert "pallet_movement_after_retired" in checks
    assert "tempering_completed_target_missed" in checks
    assert "tempering_failed_without_hold" in checks
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["pallets_alerts"]["status"] == "degraded"


def test_csv_export_ops_entities(conn: sqlite3.Connection) -> None:
    seed_ops(conn)
    returns = transfer.export_csv(conn, "returns").splitlines()
    assert returns[0].startswith("number,customer_code,order_reference")
    assert any(line.startswith("RMA-2026-0001,ACME,ORD-1,closed") for line in returns)
    pallets = transfer.export_csv(conn, "pallets").splitlines()
    assert pallets[0].startswith("pallet_type_code,kind,qty,customer_code")
    assert any(line.startswith("EUR,shipped_out,40,ACME,order,ORD-1") for line in pallets)
    jobs = transfer.export_csv(conn, "tempering_jobs").splitlines()
    assert jobs[0].startswith("number,kind,chamber_code,customer_code")
    assert any(line.startswith("JOB-2026-0001,blast_freeze,BL1,ACME,completed") for line in jobs)


def test_csv_export_missing_ops_tables_typed_error(
    conn: sqlite3.Connection,
) -> None:
    conn.executescript(
        "DROP TABLE tempering_job_lines;"
        "DROP TABLE tempering_jobs;"
        "DROP TABLE tempering_chamber_limits;"
        "DROP TABLE pallet_movements;"
        "DROP TABLE pallet_types;"
        "DROP TABLE return_lines;"
        "DROP TABLE return_authorizations;"
    )
    with pytest.raises(ValidationError, match="no return_authorizations table"):
        transfer.export_csv(conn, "returns")
    with pytest.raises(ValidationError, match="no pallet_movements, pallet_types table"):
        transfer.export_csv(conn, "pallets")
    with pytest.raises(ValidationError, match="no tempering_jobs table"):
        transfer.export_csv(conn, "tempering_jobs")
