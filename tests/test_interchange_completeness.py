"""Snapshot completeness: sites, quality, and maintenance domains."""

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


def seed_domains(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        INSERT INTO sites (id, code, name, timezone, city, country, status,
            created_at) VALUES
            (1, 'EAST', 'East depot', 'Africa/Cairo', 'Port Said', 'Egypt',
             'active', '2026-01-01T00:00:00Z'),
            (2, 'WEST', 'West depot', 'UTC', '', '', 'closed',
             '2026-01-01T00:00:00Z');
        INSERT INTO chambers (id, code, name, kind, temp_min_milli,
            temp_max_milli, target_milli, status, created_at, site_id) VALUES
            (1, 'FZ1', 'Freezer 1', 'freezer', -25000, -18000, -21000,
             'active', '2026-01-01T00:00:00Z', 1),
            (2, 'FZ2', 'Freezer 2', 'freezer', -25000, -18000, -21000,
             'active', '2026-01-01T00:00:00Z', 2),
            (3, 'CH1', 'Chiller 1', 'chiller', 0, 5000, 2000,
             'active', '2026-01-01T00:00:00Z', NULL);
        INSERT INTO sensors (id, chamber_id, code, name, installed_at,
            last_calibrated_at, calibration_due_at, status, created_at) VALUES
            (1, 1, 'S1', 'Probe 1', '2026-01-01T00:00:00Z',
             '2026-06-01T00:00:00Z', '2027-06-01T00:00:00Z', 'active',
             '2026-01-01T00:00:00Z'),
            (2, 1, 'S2', 'Old probe', '', '', '', 'retired',
             '2026-01-01T00:00:00Z');
        INSERT INTO excursions (id, chamber_id, sensor_id, started_at,
            ended_at, peak_milli, direction, severity, status,
            acknowledged_by, acknowledged_at, resolved_by, resolution_note)
            VALUES (1, 1, 1, '2026-02-01T00:00:00Z', '2026-02-01T02:00:00Z',
             -10000, 'above', 'major', 'resolved', 'sam',
             '2026-02-01T00:30:00Z', 'sam', 'door left open');
        INSERT INTO locations (id, chamber_id, code, aisle, rack, level,
            position, kind, capacity_units, status, created_at) VALUES
            (1, 1, 'FZ1-A01', 'A', '01', '1', '', 'pallet', 100, 'active',
             '2026-01-01T00:00:00Z'),
            (2, 2, 'FZ2-A01', 'A', '01', '1', '', 'pallet', 100, 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO customers (id, code, name, email, phone,
            billing_terms_days, credit_limit_cents, status, created_at) VALUES
            (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO products (id, customer_id, sku, name, unit, temp_class,
            allowed_chamber_kinds, shelf_life_days, weight_grams, status,
            created_at) VALUES
            (1, 1, 'PEAS', 'Frozen peas', 'case', 'frozen', 'freezer', 365,
             10000, 'active', '2026-01-01T00:00:00Z');
        INSERT INTO lots (id, product_id, lot_code, expiry_date, received_at,
            status, created_at) VALUES
            (1, 1, 'LOT-1', '2027-06-01', '2026-01-05T08:00:00Z',
             'available', '2026-01-05T08:00:00Z');
        INSERT INTO stock (id, lot_id, location_id, qty_units,
            reserved_units, updated_at) VALUES
            (1, 1, 1, 40, 0, '2026-01-05T09:00:00Z');
        INSERT INTO site_transfers (id, reference, from_site_id, to_site_id,
            status, carrier, note, created_at, dispatched_at, closed_at) VALUES
            (1, 'TRF-2026-0001', 1, 2, 'received', 'ColdHaul', '',
             '2026-03-01T00:00:00Z', '2026-03-02T00:00:00Z',
             '2026-03-03T00:00:00Z');
        INSERT INTO site_transfer_lines (id, transfer_id, lot_id,
            from_location_id, to_location_id, qty_planned, qty_dispatched,
            qty_received, qty_damaged, qty_short) VALUES
            (1, 1, 1, 1, 2, 10, 10, 9, 1, 0);
        INSERT INTO quality_checklists (id, code, name, description, status,
            created_at) VALUES
            (1, 'DAILY', 'Daily checks', '', 'retired',
             '2026-01-01T00:00:00Z'),
            (2, 'WEEKLY', 'Weekly checks', '', 'active',
             '2026-01-01T00:00:00Z');
        INSERT INTO quality_checklist_items (id, checklist_id, position,
            prompt, check_type, min_milli, max_milli, unit,
            severity_on_fail, required, created_at) VALUES
            (1, 1, 1, 'Air temperature', 'numeric', -25000, -18000, 'C',
             'critical', 1, '2026-01-01T00:00:00Z'),
            (2, 1, 2, 'Door seal intact', 'boolean', NULL, NULL, '',
             'major', 1, '2026-01-01T00:00:00Z'),
            (3, 2, 1, 'Floor dry', 'boolean', NULL, NULL, '', 'minor', 0,
             '2026-01-01T00:00:00Z');
        INSERT INTO quality_inspections (id, checklist_id, chamber_id, area,
            scheduled_for, status, assigned_to, started_at, completed_at,
            completed_by, result, note, created_at) VALUES
            (1, 1, 1, '', '2026-02-01', 'completed', 'sam',
             '2026-02-01T01:00:00Z', '2026-02-01T03:00:00Z', 'sam', 'fail',
             '', '2026-01-31T00:00:00Z'),
            (2, 2, NULL, 'dock', '2026-12-20', 'scheduled', 'lee', '', '',
             '', '', '', '2026-12-19T00:00:00Z');
        INSERT INTO quality_inspection_results (id, inspection_id, item_id,
            outcome, measured_milli, observed, lot_id, excursion_id, note,
            recorded_by, recorded_at) VALUES
            (1, 1, 1, 'fail', -10000, '', 1, 1, '', 'sam',
             '2026-02-01T01:30:00Z'),
            (2, 1, 2, 'pass', NULL, 'ok', NULL, NULL, '', 'sam',
             '2026-02-01T01:35:00Z');
        INSERT INTO quality_nonconformances (id, number, source,
            inspection_id, result_id, chamber_id, lot_id, excursion_id,
            severity, status, title, description, raised_by, raised_at,
            containment_note, closed_at, closed_by, closure_note, created_at)
            VALUES
            (1, 'NCR-2026-0001', 'inspection', 1, 1, 1, 1, 1, 'critical',
             'closed', 'Warm freezer', '', 'sam', '2026-02-01T03:00:00Z',
             'stock held', '2026-02-05T00:00:00Z', 'lee', 'fixed',
             '2026-02-01T03:00:00Z'),
            (2, 'NCR-2026-0002', 'manual', NULL, NULL, 1, NULL, NULL,
             'critical', 'open', 'Second issue', '', 'sam',
             '2026-12-25T00:00:00Z', '', '', '', '',
             '2026-12-25T00:00:00Z');
        INSERT INTO quality_corrective_actions (id, ncr_id, title, owner,
            due_date, status, completed_at, completed_by, completion_note,
            verified_at, verified_by, verification_note, created_at) VALUES
            (1, 1, 'Repair door', 'sam', '2026-02-04', 'closed',
             '2026-02-03T00:00:00Z', 'sam', 'done',
             '2026-02-04T00:00:00Z', 'lee', 'checked',
             '2026-02-01T04:00:00Z'),
            (2, 2, 'Investigate', 'sam', '2026-12-20', 'open', '', '', '',
             '', '', '', '2026-12-25T01:00:00Z');
        INSERT INTO maintenance_equipment (id, code, name, kind, chamber_id,
            site_id, status, manufacturer, model, serial_number,
            installed_on, warranty_until, note, created_at) VALUES
            (1, 'COMP-1', 'Compressor 1', 'compressor', 1, 1, 'retired',
             'Acme', 'X1', 'SN1', '2020-01-01', '2022-01-01', '',
             '2026-01-01T00:00:00Z'),
            (2, 'COMP-2', 'Compressor 2', 'compressor', 1, 1,
             'out_of_service', 'Acme', 'X2', 'SN2', '2024-01-01',
             '2027-01-01', '', '2026-01-01T00:00:00Z');
        INSERT INTO maintenance_plans (id, code, equipment_id, title,
            interval_days, checklist, status, last_done_on, next_due_on,
            created_at) VALUES
            (1, 'PLAN-1', 1, 'Oil check', 90, '', 'retired', '2026-01-01',
             '2026-04-01', '2026-01-01T00:00:00Z'),
            (2, 'PLAN-2', 2, 'Filter check', 30, '', 'active', '2026-11-01',
             '2026-12-01', '2026-01-01T00:00:00Z');
        INSERT INTO maintenance_work_orders (id, number, equipment_id,
            plan_id, chamber_id, title, description, priority, status,
            assignee, scheduled_for, started_at, completed_at, completed_by,
            cost_cents, downtime_minutes, resolution_note, created_at) VALUES
            (1, 'WO-2026-0001', 1, 1, 1, 'Oil change', '', 'normal', 'done',
             'sam', '2026-01-10', '2026-01-10T01:00:00Z',
             '2026-01-10T03:00:00Z', 'sam', 5000, 30, 'done',
             '2026-01-09T00:00:00Z'),
            (2, 'WO-2026-0002', 2, NULL, 1, 'Repair', '', 'urgent', 'open',
             'lee', '2026-12-20', '', '', '', 0, 0, '',
             '2026-12-19T00:00:00Z');
        INSERT INTO maintenance_calibrations (id, sensor_id, calibrated_at,
            due_at, calibrated_by, certificate_ref, note, created_at) VALUES
            (1, 1, '2026-06-01T00:00:00Z', '2027-06-01T00:00:00Z', 'lab',
             'CERT-1', '', '2026-06-01T01:00:00Z');
        INSERT INTO maintenance_downtime (id, equipment_id, chamber_id,
            work_order_id, started_at, ended_at, reason, reported_by,
            created_at) VALUES
            (1, 2, 1, 2, '2026-12-20T00:00:00Z', '', 'compressor fault',
             'sam', '2026-12-20T01:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v3_round_trip_covers_domains(conn: sqlite3.Connection) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["sites"] == 2
    assert snapshot["counts"]["quality_nonconformances"] == 2
    assert snapshot["counts"]["maintenance_equipment"] == 2
    chamber = next(row for row in snapshot["chambers"] if row["code"] == "FZ1")
    assert chamber["site_code"] == "EAST"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["site_transfer_lines"]["created"] == 1
        assert summary["counts"]["quality_inspection_results"]["created"] == 2
        assert summary["counts"]["maintenance_downtime"]["created"] == 1
        again = interchange.export_snapshot(fresh)
        assert entities(again) == entities(snapshot)

        # Identical re-import under update converges, even onto
        # closed/retired/finished records.
        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["sites"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["counts"]["maintenance_plans"]["skipped"] == 2
    finally:
        fresh.close()


def test_snapshot_v1_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 1,
        "chambers": [
            {
                "code": "FZ9",
                "name": "Freezer 9",
                "kind": "freezer",
                "temp_min_milli": -25000,
                "temp_max_milli": -18000,
                "target_milli": -21000,
                "status": "active",
                "created_at": "2026-01-01T00:00:00Z",
            }
        ],
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["chambers"]["created"] == 1
    assert summary["counts"]["sites"]["created"] == 0
    # One past the current snapshot version, whatever it is now:
    # a fixed number becomes a readable version as the format grows.
    with pytest.raises(ValidationError, match="schema_version"):
        interchange.import_snapshot(
            conn,
            {
                "format": "frostline-snapshot",
                "schema_version": interchange.SNAPSHOT_SCHEMA_VERSION + 1,
            },
        )


def test_snapshot_terminal_records_cannot_be_rewritten(
    conn: sqlite3.Connection,
) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)

    renamed = copy.deepcopy(snapshot)
    west = next(row for row in renamed["sites"] if row["code"] == "WEST")
    west["name"] = "Reopened depot"
    west["status"] = "active"
    summary = interchange.import_snapshot(conn, renamed, on_conflict="update")
    assert summary["applied"] is False
    assert any("closed" in error["error"] for error in summary["errors"])

    revived = copy.deepcopy(snapshot)
    comp = next(row for row in revived["maintenance_equipment"] if row["code"] == "COMP-1")
    comp["status"] = "active"
    summary = interchange.import_snapshot(conn, revived, on_conflict="update")
    assert summary["applied"] is False
    assert any("retired" in error["error"] for error in summary["errors"])


def test_snapshot_new_children_under_terminal_parents_refused(
    conn: sqlite3.Connection,
) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)

    extra_item = copy.deepcopy(snapshot)
    extra_item["quality_checklist_items"].append(
        {
            "checklist_code": "DAILY",
            "position": 9,
            "prompt": "Sneaked in",
            "check_type": "boolean",
            "min_milli": None,
            "max_milli": None,
            "unit": "",
            "severity_on_fail": "minor",
            "required": 0,
            "created_at": "2026-12-26T00:00:00Z",
        }
    )
    extra_item["counts"]["quality_checklist_items"] += 1
    summary = interchange.import_snapshot(conn, extra_item, on_conflict="skip")
    assert summary["applied"] is False
    assert any("retired" in error["error"] for error in summary["errors"])

    extra_plan = copy.deepcopy(snapshot)
    extra_plan["maintenance_plans"].append(
        {
            "code": "PLAN-9",
            "equipment_code": "COMP-1",
            "title": "Sneaked in",
            "interval_days": 30,
            "checklist": "",
            "status": "active",
            "last_done_on": "",
            "next_due_on": "2027-01-01",
            "created_at": "2026-12-26T00:00:00Z",
        }
    )
    extra_plan["counts"]["maintenance_plans"] += 1
    summary = interchange.import_snapshot(conn, extra_plan, on_conflict="skip")
    assert summary["applied"] is False
    assert any("retired" in error["error"] for error in summary["errors"])

    extra_action = copy.deepcopy(snapshot)
    extra_action["quality_corrective_actions"].append(
        {
            "ncr_number": "NCR-2026-0001",
            "title": "Sneaked in",
            "owner": "sam",
            "due_date": "2027-01-01",
            "status": "open",
            "completed_at": "",
            "completed_by": "",
            "completion_note": "",
            "verified_at": "",
            "verified_by": "",
            "verification_note": "",
            "created_at": "2026-12-26T00:00:00Z",
        }
    )
    extra_action["counts"]["quality_corrective_actions"] += 1
    summary = interchange.import_snapshot(conn, extra_action, on_conflict="skip")
    assert summary["applied"] is False
    assert any("closed" in error["error"] for error in summary["errors"])


def test_snapshot_chamber_assignment_into_closed_site_refused(
    conn: sqlite3.Connection,
) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)
    moved = copy.deepcopy(snapshot)
    chiller = next(row for row in moved["chambers"] if row["code"] == "CH1")
    chiller["site_code"] = "WEST"
    summary = interchange.import_snapshot(conn, moved, on_conflict="update")
    assert summary["applied"] is False
    assert any("closed" in error["error"] for error in summary["errors"])
    row = conn.execute("SELECT site_id FROM chambers WHERE code = 'CH1'").fetchone()
    assert row["site_id"] is None


def test_snapshot_invalid_domain_rows_rejected(conn: sqlite3.Connection) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)

    unmeasured = copy.deepcopy(snapshot)
    unmeasured["quality_inspection_results"][0]["measured_milli"] = None
    summary = interchange.import_snapshot(conn, unmeasured, on_conflict="update")
    assert summary["applied"] is False
    assert any("measured" in error["error"] for error in summary["errors"])

    over = copy.deepcopy(snapshot)
    over["site_transfer_lines"][0]["qty_received"] = 11
    summary = interchange.import_snapshot(conn, over, on_conflict="update")
    assert summary["applied"] is False
    assert any("exceed" in error["error"] for error in summary["errors"])

    unknown_site = copy.deepcopy(snapshot)
    unknown_site["maintenance_equipment"][0]["site_code"] = "NOPE"
    summary = interchange.import_snapshot(conn, unknown_site, on_conflict="update")
    assert summary["applied"] is False
    assert any("NOPE" in error["error"] for error in summary["errors"])


def test_csv_export_sites_and_equipment(conn: sqlite3.Connection) -> None:
    seed_domains(conn)
    sites_csv = transfer.export_csv(conn, "sites")
    assert sites_csv.splitlines()[0] == "code,name,timezone,city,country,status,created_at"
    assert "EAST,East depot,Africa/Cairo,Port Said,Egypt,active" in sites_csv

    equipment_csv = transfer.export_csv(conn, "equipment")
    assert "COMP-1,Compressor 1,compressor,FZ1,EAST,retired" in equipment_csv

    chambers_csv = transfer.export_csv(conn, "chambers")
    assert "site_code" in chambers_csv.splitlines()[0]
    assert "FZ1" in chambers_csv and "EAST" in chambers_csv


def test_doctor_and_health_domain_findings(conn: sqlite3.Connection) -> None:
    seed_domains(conn)
    report = backup_module.doctor(conn, now=NOW)
    checks = {finding["check"] for finding in report["findings"]}
    assert "chamber_in_closed_site" in checks
    assert "inspection_overdue" in checks
    assert "ncr_open_critical" in checks
    assert "corrective_action_overdue" in checks
    assert "maintenance_plan_overdue" in checks
    assert "work_order_overdue" in checks
    assert "equipment_out_of_service" in checks
    assert "downtime_open_stale" in checks

    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    by_name = {check["name"]: check for check in health["checks"]}
    assert by_name["quality_alerts"]["status"] == "degraded"
    assert by_name["quality_alerts"]["critical_open"] == 1
    assert by_name["maintenance_alerts"]["status"] == "degraded"
    assert by_name["maintenance_alerts"]["plans_overdue"] == 1
    assert by_name["transfers_in_transit"]["status"] == "ok"
    assert health["status"] == "degraded"


def test_snapshot_missing_domain_tables_is_typed(conn: sqlite3.Connection) -> None:
    seed_domains(conn)
    snapshot = interchange.export_snapshot(conn)
    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(
            "DROP TABLE maintenance_downtime;"
            "DROP TABLE maintenance_calibrations;"
            "DROP TABLE maintenance_work_orders;"
            "DROP TABLE maintenance_plans;"
            "DROP TABLE maintenance_equipment;"
        )
        with pytest.raises(ValidationError, match="maintenance_equipment"):
            interchange.import_snapshot(fresh, snapshot)
        # Export from the older schema reads the section as empty.
        exported = interchange.export_snapshot(fresh)
        assert exported["maintenance_equipment"] == []
    finally:
        fresh.close()
