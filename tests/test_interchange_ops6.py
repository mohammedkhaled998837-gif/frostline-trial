"""Snapshot v11 completeness: incidents, onboarding, transport."""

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

# Orders are not snapshot entities, so a restore seeds them (and
# the site, chamber, and customers the new sections name) before
# importing, the same way receipts are seeded for cross-dock.
PARENTS = """
INSERT INTO sites (id, code, name, timezone, city, country,
    status, created_at) VALUES
    (1, 'NORTH', 'North depot', 'UTC', '', '', 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO chambers (id, code, name, kind, temp_min_milli,
    temp_max_milli, target_milli, status, created_at, site_id)
    VALUES
    (1, 'FRZ-1', 'Freezer 1', 'freezer', -25000, -18000,
     -20000, 'active', '2026-01-01T00:00:00Z', 1);
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at)
    VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Retail', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (3, 'GAMMA', 'Gamma Wholesale', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO orders (id, customer_id, reference, status,
    created_at) VALUES
    (1, 1, 'ORD-1', 'delivered', '2026-12-18T09:00:00Z'),
    (2, 1, 'ORD-2', 'shipped', '2026-12-18T09:00:00Z'),
    (3, 2, 'ORD-3', 'shipped', '2026-12-23T09:00:00Z'),
    (4, 3, 'ORD-4', 'confirmed', '2026-12-23T09:00:00Z');
"""

ENTITIES = (
    "incidents",
    "incident_timeline",
    "incident_actions",
    "onboarding_templates",
    "onboarding_template_items",
    "onboarding_cases",
    "onboarding_documents",
    "transport_routes",
    "transport_stops",
    "transport_temp_checks",
)


def seed_ops6(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO incidents (id, number, category, severity,
            status, title, description, site_id, chamber_id,
            reported_by, occurred_at, reported_at, containment,
            root_cause, excursion_ref, claim_ref, work_order_ref,
            effectiveness_result, effectiveness_note,
            effectiveness_checked_by, effectiveness_checked_at,
            closed_at, closure_note, cancel_reason, created_at,
            updated_at) VALUES
            (1, 'INC-2026-0001', 'temperature', 'critical',
             'closed', 'Freezer warmed overnight', '', 1, 1,
             'sam', '2026-12-01T02:00:00Z',
             '2026-12-01T06:00:00Z', 'Moved stock to FRZ-2',
             'Door seal split', 'EXC-9', '', 'WO-2026-0007',
             'pass', 'Held band for a week', 'lee',
             '2026-12-10T09:00:00Z', '2026-12-10T10:00:00Z',
             'Seal replaced', '', '2026-12-01T06:00:00Z',
             '2026-12-10T10:00:00Z'),
            (2, 'INC-2026-0002', 'safety', 'high', 'open',
             'Forklift near miss', '', 1, NULL, 'lee',
             '2026-11-01T08:00:00Z', '2026-11-01T09:00:00Z',
             '', '', '', '', '', '', '', '', '', '', '', '',
             '2026-11-01T09:00:00Z', '2026-11-01T09:00:00Z'),
            (3, 'INC-2026-0003', 'quality', 'low', 'cancelled',
             'Duplicate report', '', NULL, NULL, 'sam',
             '2026-12-05T08:00:00Z', '2026-12-05T09:00:00Z',
             '', '', '', '', '', '', '', '', '', '', '',
             'same as INC-2026-0001', '2026-12-05T09:00:00Z',
             '2026-12-05T10:00:00Z');
        INSERT INTO incident_timeline (id, incident_id, kind,
            body, author, entry_at, created_at) VALUES
            (1, 1, 'status', 'Investigation started', 'lee',
             '2026-12-01T07:00:00Z', '2026-12-01T07:00:00Z'),
            (2, 1, 'note', 'Seal photos filed', 'sam',
             '2026-12-02T09:00:00Z', '2026-12-02T09:00:00Z'),
            (3, 1, 'note', 'Seal photos filed', 'sam',
             '2026-12-02T09:00:00Z', '2026-12-02T09:00:00Z'),
            (4, 2, 'note', 'CCTV requested', 'lee',
             '2026-11-02T09:00:00Z', '2026-11-02T09:00:00Z');
        INSERT INTO incident_actions (id, incident_id, kind,
            description, owner, due_date, status, completed_at,
            completion_note, cancel_reason, created_at,
            updated_at) VALUES
            (1, 1, 'corrective', 'Replace door seal', 'lee',
             '2026-12-03', 'completed',
             '2026-12-02T15:00:00Z', 'Done', '',
             '2026-12-01T08:00:00Z', '2026-12-02T15:00:00Z'),
            (2, 1, 'preventive', 'Weekly seal inspection',
             'sam', '2026-12-20', 'cancelled', '',
             '', 'covered by maintenance plan',
             '2026-12-01T08:00:00Z', '2026-12-03T09:00:00Z'),
            (3, 2, 'corrective', 'Repaint pedestrian lanes',
             'lee', '2026-12-20', 'open', '', '', '',
             '2026-11-02T10:00:00Z', '2026-11-02T10:00:00Z');
        INSERT INTO onboarding_templates (id, code, name,
            status, review_interval_days, note, created_at,
            retired_at) VALUES
            (1, 'STD', 'Standard customer', 'active', 365, '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'OLD', 'Legacy checklist', 'retired', 365, '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO onboarding_template_items (id, template_id,
            item_code, label, kind, required, requires_expiry)
            VALUES
            (1, 1, 'LICENCE', 'Trade licence', 'licence', 1, 1),
            (2, 1, 'INSURANCE', 'Insurance', 'insurance', 1, 1),
            (3, 2, 'LICENCE', 'Trade licence', 'licence', 1, 0);
        INSERT INTO onboarding_cases (id, number, customer_id,
            template_id, status, risk_rating, submitted_at,
            decided_at, decision_reason, approved_at,
            next_review_at, last_reviewed_at, suspended_at,
            suspension_reason, note, created_at, updated_at)
            VALUES
            (1, 'ONB-2026-0001', 1, 1, 'approved', 'low',
             '2026-05-20T09:00:00Z', '2026-06-01T09:00:00Z',
             '', '2026-06-01T09:00:00Z', '2026-12-01', '',
             '', '', '', '2026-05-15T09:00:00Z',
             '2026-06-01T09:00:00Z'),
            (2, 'ONB-2026-0002', 2, 2, 'rejected', '', '',
             '2026-05-10T09:00:00Z', 'no licence', '', '', '',
             '', '', '', '2026-05-01T09:00:00Z',
             '2026-05-10T09:00:00Z'),
            (3, 'ONB-2026-0003', 3, 1, 'draft', '', '', '', '',
             '', '', '', '', '', '', '2026-12-20T09:00:00Z',
             '2026-12-20T09:00:00Z');
        INSERT INTO onboarding_documents (id, case_id, item_code,
            label, kind, required, requires_expiry, status,
            reference, issued_at, expires_at, verified_at,
            verified_by, rejection_reason, waiver_reason, note,
            created_at, updated_at) VALUES
            (1, 1, 'LICENCE', 'Trade licence', 'licence', 1, 1,
             'verified', 'LIC-1', '2025-12-21', '2026-12-20',
             '2026-05-25T09:00:00Z', 'lee', '', '', '',
             '2026-05-15T09:00:00Z', '2026-05-25T09:00:00Z'),
            (2, 1, 'INSURANCE', 'Insurance', 'insurance', 1, 1,
             'waived', '', '', '', '', '', '',
             'parent policy covers', '',
             '2026-05-15T09:00:00Z', '2026-05-25T09:00:00Z'),
            (3, 2, 'LICENCE', 'Trade licence', 'licence', 1, 0,
             'pending', '', '', '', '', '', '', '', '',
             '2026-05-01T09:00:00Z', '2026-05-01T09:00:00Z'),
            (4, 3, 'LICENCE', 'Trade licence', 'licence', 1, 1,
             'received', 'LIC-9', '2026-01-01', '2027-01-01',
             '', '', '', '', '', '2026-12-20T09:00:00Z',
             '2026-12-21T09:00:00Z');
        INSERT INTO transport_routes (id, number, route_date,
            vehicle_plate, driver_name, status,
            planned_depart_at, departed_at, completed_at,
            cancelled_at, cancel_reason, temp_min_milli,
            temp_max_milli, fuel_cents, tolls_cents,
            driver_cents, note, created_at) VALUES
            (1, 'RTE-2026-0001', '2026-12-20', 'TRK-1', 'sam',
             'completed', '2026-12-20T07:00:00Z',
             '2026-12-20T07:05:00Z', '2026-12-20T15:00:00Z',
             '', '', -22000, -18000, 4500, 300, 12000, '',
             '2026-12-19T09:00:00Z'),
            (2, 'RTE-2026-0002', '2026-12-24', 'TRK-2', 'lee',
             'in_progress', '', '2026-12-24T07:00:00Z', '', '',
             '', -22000, -18000, 0, 0, 0, '',
             '2026-12-23T09:00:00Z'),
            (3, 'RTE-2026-0003', '2026-12-21', 'TRK-1', 'sam',
             'cancelled', '', '', '',
             '2026-12-21T06:00:00Z', 'vehicle in workshop',
             NULL, NULL, 0, 0, 0, '', '2026-12-20T09:00:00Z');
        INSERT INTO transport_stops (id, route_id, sequence,
            order_id, status, planned_at, arrived_at,
            departed_at, expected_qty, received_qty,
            signature_name, exception_kind, exception_note,
            note, created_at) VALUES
            (1, 1, 1, 1, 'delivered', '2026-12-20T09:00:00Z',
             '2026-12-20T09:05:00Z', '2026-12-20T09:20:00Z',
             10, 10, 'A. Buyer', '', '', '',
             '2026-12-19T09:00:00Z'),
            (2, 1, 2, 2, 'failed', '2026-12-20T11:00:00Z',
             '2026-12-20T11:10:00Z', '2026-12-20T11:15:00Z',
             5, 0, '', 'refused', 'premises closed', '',
             '2026-12-19T09:00:00Z'),
            (3, 2, 1, 3, 'arrived', '2026-12-24T09:00:00Z',
             '2026-12-24T09:10:00Z', '', 8, NULL, '', '', '',
             '', '2026-12-23T09:00:00Z');
        INSERT INTO transport_temp_checks (id, route_id,
            checked_at, temp_milli, note, created_at) VALUES
            (1, 1, '2026-12-20T08:00:00Z', -20000, '',
             '2026-12-20T08:00:00Z'),
            (2, 1, '2026-12-20T08:00:00Z', -20000, '',
             '2026-12-20T08:00:00Z'),
            (3, 2, '2026-12-24T08:00:00Z', -15000, 'door open',
             '2026-12-24T08:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v11_round_trip_ops6(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("incidents", 3),
        ("incident_timeline", 4),
        ("incident_actions", 3),
        ("onboarding_templates", 2),
        ("onboarding_template_items", 3),
        ("onboarding_cases", 3),
        ("onboarding_documents", 4),
        ("transport_routes", 3),
        ("transport_stops", 3),
        ("transport_temp_checks", 3),
    ):
        assert snapshot["counts"][entity] == count, entity
    incident = snapshot["incidents"][0]
    assert incident["site_code"] == "NORTH"
    assert incident["chamber_code"] == "FRZ-1"
    stop = snapshot["transport_stops"][0]
    assert stop["order_reference"] == "ORD-1"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["incidents"]["created"] == 3
        assert summary["counts"]["incident_timeline"]["created"] == 4
        assert summary["counts"]["onboarding_cases"]["created"] == 3
        assert summary["counts"]["transport_routes"]["created"] == 3
        assert summary["counts"]["transport_temp_checks"]["created"] == 3
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["incident_timeline"]["updated"] == 4
        assert converged["counts"]["onboarding_documents"]["updated"] == 4
        assert converged["counts"]["transport_temp_checks"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["incidents"]["skipped"] == 3
        assert skipped["counts"]["transport_routes"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v10_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 10,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops6_incident_guards(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_incident(document: dict) -> None:
        row = document["incidents"][0]
        row["status"] = "investigating"
        row["closed_at"] = ""
        row["effectiveness_result"] = ""
        row["effectiveness_checked_at"] = ""

    assert "closed" in rejected(revive_incident)

    def new_action_under_closed(document: dict) -> None:
        document["incident_actions"].append(
            {
                "incident_number": "INC-2026-0001",
                "kind": "preventive",
                "description": "Extra audit",
                "owner": "sam",
                "due_date": "2027-01-15",
                "status": "open",
            }
        )
        document["counts"]["incident_actions"] += 1

    assert "children cannot be added" in rejected(new_action_under_closed)

    def lifecycle_entry_under_closed(document: dict) -> None:
        document["incident_timeline"].append(
            {
                "incident_number": "INC-2026-0001",
                "kind": "status",
                "body": "Reopened quietly",
                "author": "sam",
                "entry_at": "2026-12-11T09:00:00Z",
                "created_at": "2026-12-11T09:00:00Z",
            }
        )
        document["counts"]["incident_timeline"] += 1

    assert "late-evidence" in rejected(lifecycle_entry_under_closed)

    # A late-evidence note is the one addition the service
    # itself allows after closure.
    document = copy.deepcopy(snapshot)
    document["incident_timeline"].append(
        {
            "incident_number": "INC-2026-0001",
            "kind": "note",
            "body": "Insurer report filed",
            "author": "sam",
            "entry_at": "2026-12-11T09:00:00Z",
            "created_at": "2026-12-11T09:00:00Z",
        }
    )
    document["counts"]["incident_timeline"] += 1
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["incident_timeline"]["created"] == 1

    def drop_completed_action(document: dict) -> None:
        document["incident_actions"] = [
            row for row in document["incident_actions"] if row["description"] != "Replace door seal"
        ]
        document["counts"]["incident_actions"] -= 1

    assert "no completed action" in _rejected_fresh(snapshot, drop_completed_action)


def test_snapshot_ops6_onboarding_guards(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def reopen_template(document: dict) -> None:
        row = next(r for r in document["onboarding_templates"] if r["code"] == "OLD")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(reopen_template)

    def new_item_under_retired(document: dict) -> None:
        document["onboarding_template_items"].append(
            {
                "template_code": "OLD",
                "item_code": "TAX",
                "label": "Tax id",
                "kind": "tax_id",
                "required": 1,
                "requires_expiry": 0,
            }
        )
        document["counts"]["onboarding_template_items"] += 1

    assert "children cannot be added" in rejected(new_item_under_retired)

    def rewrite_rejected_case(document: dict) -> None:
        row = next(r for r in document["onboarding_cases"] if r["number"] == "ONB-2026-0002")
        row["note"] = "rewritten"

    assert "rejected" in rejected(rewrite_rejected_case)

    def new_document_under_rejected(document: dict) -> None:
        document["onboarding_documents"].append(
            {
                "case_number": "ONB-2026-0002",
                "item_code": "TAX",
                "label": "Tax id",
                "kind": "tax_id",
                "required": 1,
                "requires_expiry": 0,
                "status": "pending",
            }
        )
        document["counts"]["onboarding_documents"] += 1

    assert "children cannot be added" in rejected(new_document_under_rejected)

    def unverified_approval(document: dict) -> None:
        row = next(
            r
            for r in document["onboarding_documents"]
            if r["case_number"] == "ONB-2026-0001" and r["item_code"] == "LICENCE"
        )
        row["status"] = "pending"
        row["verified_at"] = ""
        row["verified_by"] = ""

    assert "not verified" in _rejected_fresh(snapshot, unverified_approval)


def test_snapshot_ops6_transport_guards(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_route(document: dict) -> None:
        row = document["transport_routes"][0]
        row["status"] = "in_progress"
        row["completed_at"] = ""

    assert "completed" in rejected(revive_route)

    def new_stop_under_completed(document: dict) -> None:
        document["transport_stops"].append(
            {
                "route_number": "RTE-2026-0001",
                "sequence": 9,
                "order_reference": "ORD-4",
                "status": "pending",
                "expected_qty": 1,
            }
        )
        document["counts"]["transport_stops"] += 1

    assert "children cannot be added" in rejected(new_stop_under_completed)

    def over_received(document: dict) -> None:
        document["transport_stops"][0]["received_qty"] = 99

    assert "above expected" in rejected(over_received)

    def check_before_departure(document: dict) -> None:
        row = next(
            r for r in document["transport_temp_checks"] if r["route_number"] == "RTE-2026-0002"
        )
        row["checked_at"] = "2026-12-24T06:00:00Z"

    assert "predates" in rejected(check_before_departure)

    def open_stop_on_completed(document: dict) -> None:
        row = document["transport_stops"][0]
        row["status"] = "pending"
        row["arrived_at"] = ""
        row["departed_at"] = ""
        row["received_qty"] = None
        row["signature_name"] = ""

    assert "stops still open" in _rejected_fresh(snapshot, open_stop_on_completed)


def test_snapshot_ops6_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "transport_temp_checks",
        "transport_stops",
        "transport_routes",
        "onboarding_documents",
        "onboarding_cases",
        "onboarding_template_items",
        "onboarding_templates",
        "incident_actions",
        "incident_timeline",
        "incidents",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="incidents"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="incidents"):
        transfer.export_csv(conn, "incidents")


def test_ops6_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops6(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    for error_check in (
        "incident_incoherent",
        "incident_closure_gate",
        "incident_child_incoherent",
        "onboarding_case_incoherent",
        "onboarding_document_incoherent",
        "onboarding_approval_gate",
        "transport_route_incoherent",
        "transport_stop_incoherent",
        "transport_temp_check_incoherent",
    ):
        assert error_check not in names
    for warning_check in (
        "incident_action_overdue",
        "incident_open_stale",
        "onboarding_document_expired",
        "onboarding_review_overdue",
        "transport_route_stale",
        "transport_temp_excursion",
    ):
        assert warning_check in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["incidents_alerts"]["status"] == "degraded"
    assert checks["onboarding_alerts"]["status"] == "degraded"
    assert checks["transport_alerts"]["status"] == "degraded"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "INC-2026-0001,temperature,critical,closed" in transfer.export_csv(conn, "incidents")
    assert "RTE-2026-0001,1,ORD-1,delivered" in transfer.export_csv(conn, "transport_stops")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE incidents SET root_cause = '' WHERE id = 1;
        UPDATE onboarding_documents SET status = 'pending',
            verified_at = '' WHERE id = 1;
        UPDATE transport_stops SET status = 'pending',
            arrived_at = '', departed_at = '',
            received_qty = NULL, signature_name = ''
            WHERE id = 1;
        UPDATE transport_temp_checks
            SET checked_at = '2026-12-24T06:00:00Z' WHERE id = 3;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "incident_closure_gate" in names
    assert "onboarding_approval_gate" in names
    assert "transport_route_incoherent" in names
    assert "transport_temp_check_incoherent" in names
