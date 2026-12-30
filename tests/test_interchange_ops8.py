"""Snapshot v13 completeness: budgets, training, visitors."""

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

# The site and workers are earlier snapshot entities; a restore
# seeds them before importing.
PARENTS = """
INSERT INTO sites (id, code, name, timezone, city, country,
    status, created_at) VALUES
    (1, 'NORTH', 'North depot', 'UTC', '', '', 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO labour_workers (id, code, name, role,
    hourly_rate_cents, status, note, created_at,
    status_changed_at) VALUES
    (1, 'W-1', 'Sam Picker', 'picker', 1500, 'active', '',
     '2026-01-01T00:00:00Z', ''),
    (2, 'W-2', 'Lee Loader', 'loader', 1400, 'active', '',
     '2026-01-01T00:00:00Z', '');
"""

ENTITIES = (
    "cost_centres",
    "budgets",
    "budget_lines",
    "budget_actuals",
    "budget_revisions",
    "training_courses",
    "training_course_roles",
    "training_sessions",
    "training_enrolments",
    "training_competencies",
    "visitor_companies",
    "visits",
)


def seed_ops8(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO cost_centres (id, code, name, kind, status,
            site_id, manager, note, created_at, updated_at) VALUES
            (1, 'OPS', 'Operations', 'warehouse', 'active', 1,
             'lee', '', '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z'),
            (2, 'OLD', 'Old hall', 'operations', 'closed', NULL,
             '', '', '2024-01-01T00:00:00Z',
             '2025-06-01T00:00:00Z');
        INSERT INTO budgets (id, year, status, approved_at,
            approved_by, locked_at, locked_by, note, created_at,
            updated_at) VALUES
            (1, 2026, 'approved', '2026-01-10T09:00:00Z', 'lee',
             '', '', '', '2026-01-02T09:00:00Z',
             '2026-01-10T09:00:00Z'),
            (2, 2025, 'locked', '2025-01-10T09:00:00Z', 'lee',
             '2026-01-15T09:00:00Z', 'lee', '',
             '2025-01-02T09:00:00Z', '2026-01-15T09:00:00Z'),
            (3, 2024, 'draft', '', '', '', '', '',
             '2024-01-02T09:00:00Z', '2024-01-02T09:00:00Z');
        INSERT INTO budget_lines (id, budget_id, cost_centre_id,
            category, month, amount_cents, created_at,
            updated_at) VALUES
            (1, 1, 1, 'ENERGY', 1, 100000,
             '2026-01-02T09:00:00Z', '2026-01-02T09:00:00Z'),
            (2, 1, 1, 'ENERGY', 2, 100000,
             '2026-01-02T09:00:00Z', '2026-01-02T09:00:00Z'),
            (3, 2, 1, 'ENERGY', 1, 90000,
             '2025-01-02T09:00:00Z', '2025-01-02T09:00:00Z'),
            (4, 3, 1, 'ENERGY', 1, 80000,
             '2024-01-02T09:00:00Z', '2024-01-02T09:00:00Z');
        INSERT INTO budget_actuals (id, budget_id,
            cost_centre_id, category, month, amount_cents,
            source, reference, note, created_at) VALUES
            (1, 1, 1, 'ENERGY', 1, 95000, 'manual', 'INV-1', '',
             '2026-02-01T09:00:00Z'),
            (2, 1, 1, 'LABOUR', 1, 5000, 'import', '', 'payroll',
             '2026-02-02T09:00:00Z'),
            (3, 1, 1, 'LABOUR', 1, 5000, 'import', '', 'payroll',
             '2026-02-02T09:00:00Z'),
            (4, 2, 1, 'ENERGY', 1, 88000, 'manual', 'INV-0', '',
             '2025-02-01T09:00:00Z');
        INSERT INTO budget_revisions (id, budget_id,
            revision_no, kind, cost_centre_code, category,
            month, old_amount_cents, new_amount_cents, reason,
            actor, created_at) VALUES
            (1, 1, 1, 'line_set', 'OPS', 'ENERGY', 1, NULL,
             100000, '', 'lee', '2026-01-02T09:00:00Z'),
            (2, 1, 2, 'line_set', 'OPS', 'ENERGY', 2, NULL,
             100000, '', 'lee', '2026-01-02T09:00:00Z'),
            (3, 1, 3, 'approved', '', '', 0, NULL, NULL, '',
             'lee', '2026-01-10T09:00:00Z'),
            (4, 2, 1, 'line_set', 'OPS', 'ENERGY', 1, NULL,
             90000, '', 'lee', '2025-01-02T09:00:00Z'),
            (5, 2, 2, 'approved', '', '', 0, NULL, NULL, '',
             'lee', '2025-01-10T09:00:00Z'),
            (6, 2, 3, 'locked', '', '', 0, NULL, NULL, '',
             'lee', '2026-01-15T09:00:00Z'),
            (7, 3, 1, 'line_set', 'OPS', 'ENERGY', 1, NULL,
             80000, '', 'lee', '2024-01-02T09:00:00Z');
        INSERT INTO training_courses (id, code, title,
            category, validity_months, duration_minutes,
            assessment_required, status, description,
            created_at, updated_at) VALUES
            (1, 'FLT', 'Forklift refresher', 'equipment', 12,
             240, 1, 'active', '', '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z'),
            (2, 'FIRST-AID', 'First aid', 'safety', 36, 360, 0,
             'active', '', '2026-01-01T00:00:00Z',
             '2026-01-01T00:00:00Z'),
            (3, 'OLD-COURSE', 'Legacy induction', 'compliance',
             0, 60, 0, 'retired', '',
             '2020-01-01T00:00:00Z', '2025-06-01T00:00:00Z');
        INSERT INTO training_course_roles (course_id, role)
            VALUES (1, 'picker'), (1, 'loader'), (2, 'picker');
        INSERT INTO training_sessions (id, number, course_id,
            scheduled_on, trainer, location, capacity, status,
            completed_on, cancelled_reason, created_at,
            updated_at) VALUES
            (1, 'TRN-2026-0001', 1, '2026-12-01', 'pat',
             'yard', 2, 'completed', '2026-12-01', '',
             '2026-11-20T09:00:00Z', '2026-12-01T16:00:00Z'),
            (2, 'TRN-2026-0002', 2, '2026-12-20', 'pat',
             'office', 10, 'scheduled', '', '',
             '2026-12-01T09:00:00Z', '2026-12-01T09:00:00Z'),
            (3, 'TRN-2026-0003', 3, '2025-05-01', '', '', 5,
             'cancelled', '', 'trainer ill',
             '2025-04-20T09:00:00Z', '2025-04-30T09:00:00Z');
        INSERT INTO training_enrolments (id, session_id,
            worker_id, status, assessment, score_percent,
            enrolled_at, marked_at) VALUES
            (1, 1, 1, 'attended', 'pass', 90,
             '2026-11-21T09:00:00Z', '2026-12-01T16:00:00Z'),
            (2, 1, 2, 'attended', 'fail', 40,
             '2026-11-21T09:00:00Z', '2026-12-01T16:00:00Z'),
            (3, 2, 1, 'enrolled', '', NULL,
             '2026-12-02T09:00:00Z', ''),
            (4, 3, 2, 'cancelled', '', NULL,
             '2025-04-21T09:00:00Z', '2025-04-30T09:00:00Z');
        INSERT INTO training_competencies (id, worker_id,
            course_id, achieved_on, expires_on, source,
            session_id, certificate_ref, note, recorded_at)
            VALUES
            (1, 1, 1, '2026-12-01', '2027-12-01', 'session', 1,
             '', '', '2026-12-01T16:00:00Z'),
            (2, 2, 2, '2024-01-15', '2027-01-15', 'manual',
             NULL, 'FA-1', '', '2024-01-20T09:00:00Z'),
            (3, 1, 3, '2020-01-01', '', 'manual', NULL, '', '',
             '2020-01-02T09:00:00Z');
        INSERT INTO visitor_companies (id, code, name, kind,
            status, insurance_expiry, insurance_reference,
            contact_name, contact_email, contact_phone,
            approved_at, created_at, updated_at) VALUES
            (1, 'ACME-CONTRACTOR', 'Acme Contracting',
             'contractor', 'approved', '2027-06-30', 'POL-1',
             'amy', 'amy@acme.example', '',
             '2026-01-05T09:00:00Z', '2026-01-02T09:00:00Z',
             '2026-01-05T09:00:00Z'),
            (2, 'EXPCO', 'Expiring Co', 'contractor',
             'approved', '2027-01-10', 'POL-2', '', '', '',
             '2026-01-05T09:00:00Z', '2026-01-02T09:00:00Z',
             '2026-01-05T09:00:00Z'),
            (3, 'OLDCO', 'Old Supplier', 'supplier',
             'suspended', '2026-01-31', '', '', '', '',
             '2025-01-05T09:00:00Z', '2025-01-02T09:00:00Z',
             '2026-02-01T09:00:00Z'),
            (4, 'NEWCO', 'New Co', 'contractor', 'pending', '',
             '', '', '', '', '', '2026-12-20T09:00:00Z',
             '2026-12-20T09:00:00Z');
        INSERT INTO visits (id, number, visitor_name,
            company_id, site_id, host, purpose, status,
            expected_from, expected_until, checked_in_at,
            checked_out_at, badge_number, induction_ack_at,
            escort_required, vehicle_plate, cancel_reason,
            created_at, updated_at) VALUES
            (1, 'VIS-2026-0001', 'Amy Fitter', 1, 1, 'lee',
             'compressor service', 'checked_out',
             '2026-12-20T08:00:00Z', '2026-12-20T16:00:00Z',
             '2026-12-20T08:05:00Z', '2026-12-20T15:00:00Z',
             'B1', '2026-12-20T08:00:00Z', 0, '',
             '', '2026-12-19T09:00:00Z',
             '2026-12-20T15:00:00Z'),
            (2, 'VIS-2026-0002', 'Ben Rigger', 2, 1, 'lee',
             'racking repair', 'checked_in',
             '2026-12-26T08:00:00Z', '2026-12-26T10:00:00Z',
             '2026-12-26T08:10:00Z', '', 'B2',
             '2026-12-26T08:05:00Z', 1, 'AB12CDE', '',
             '2026-12-24T09:00:00Z', '2026-12-26T08:10:00Z'),
            (3, 'VIS-2026-0003', 'Cat New', 4, 1, 'sam',
             'site tour', 'expected',
             '2026-12-28T09:00:00Z', '2026-12-28T11:00:00Z',
             '', '', '', '', 0, '', '',
             '2026-12-24T09:00:00Z', '2026-12-24T09:00:00Z'),
            (4, 'VIS-2026-0004', 'Dan Away', NULL, NULL, 'sam',
             'audit', 'cancelled',
             '2026-12-21T09:00:00Z', '2026-12-21T11:00:00Z',
             '', '', '', '', 0, '', 'host away',
             '2026-12-20T09:00:00Z', '2026-12-21T08:00:00Z'),
            (5, 'VIS-2026-0005', 'Eve Ghost', 3, 1, 'lee',
             'delivery', 'no_show',
             '2026-12-22T09:00:00Z', '2026-12-22T11:00:00Z',
             '', '', '', '', 0, '', '',
             '2026-12-20T09:00:00Z', '2026-12-22T12:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v13_round_trip_ops8(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("cost_centres", 2),
        ("budgets", 3),
        ("budget_lines", 4),
        ("budget_actuals", 4),
        ("budget_revisions", 7),
        ("training_courses", 3),
        ("training_course_roles", 3),
        ("training_sessions", 3),
        ("training_enrolments", 4),
        ("training_competencies", 3),
        ("visitor_companies", 4),
        ("visits", 5),
    ):
        assert snapshot["counts"][entity] == count, entity
    assert snapshot["cost_centres"][0]["site_code"] in ("NORTH", "")
    assert snapshot["visits"][0]["company_code"] == "ACME-CONTRACTOR"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["cost_centres"]["created"] == 2
        assert summary["counts"]["budget_actuals"]["created"] == 4
        assert summary["counts"]["budget_revisions"]["created"] == 7
        assert summary["counts"]["training_competencies"]["created"] == 3
        assert summary["counts"]["visits"]["created"] == 5
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["budget_actuals"]["updated"] == 4
        assert converged["counts"]["budget_revisions"]["updated"] == 7
        assert converged["counts"]["training_course_roles"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["cost_centres"]["skipped"] == 2
        assert skipped["counts"]["visits"]["skipped"] == 5
    finally:
        fresh.close()


def test_snapshot_v12_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 12,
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


def test_snapshot_ops8_budget_guards(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_centre(document: dict) -> None:
        row = next(r for r in document["cost_centres"] if r["code"] == "OLD")
        row["status"] = "active"

    assert "closed" in rejected(revive_centre)

    def new_line_under_closed(document: dict) -> None:
        document["budget_lines"].append(
            {
                "budget_year": 2026,
                "cost_centre_code": "OLD",
                "category": "ENERGY",
                "month": 3,
                "amount_cents": 1000,
            }
        )
        document["counts"]["budget_lines"] += 1

    assert "closed" in rejected(new_line_under_closed)

    def revive_budget(document: dict) -> None:
        row = next(r for r in document["budgets"] if r["year"] == 2025)
        row["status"] = "approved"
        row["locked_at"] = ""
        row["locked_by"] = ""

    assert "locked" in rejected(revive_budget)

    def new_actual_under_locked(document: dict) -> None:
        document["budget_actuals"].append(
            {
                "budget_year": 2025,
                "cost_centre_code": "OPS",
                "category": "ENERGY",
                "month": 2,
                "amount_cents": 1000,
                "reference": "INV-LATE",
            }
        )
        document["counts"]["budget_actuals"] += 1

    assert "locked" in rejected(new_actual_under_locked)

    def revision_gap(document: dict) -> None:
        row = next(
            r
            for r in document["budget_revisions"]
            if r["budget_year"] == 2026 and r["revision_no"] == 2
        )
        row["revision_no"] = 9

    assert "contiguously" in _rejected_fresh(snapshot, revision_gap)

    def actual_on_draft(document: dict) -> None:
        document["budget_actuals"][0]["budget_year"] = 2024

    assert "draft" in _rejected_fresh(snapshot, actual_on_draft)


def test_snapshot_ops8_training_guards(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_course(document: dict) -> None:
        row = next(r for r in document["training_courses"] if r["code"] == "OLD-COURSE")
        row["status"] = "active"

    assert "retired" in rejected(revive_course)

    def new_role_under_retired(document: dict) -> None:
        document["training_course_roles"].append({"course_code": "OLD-COURSE", "role": "picker"})
        document["counts"]["training_course_roles"] += 1

    assert "children cannot be added" in rejected(new_role_under_retired)

    def new_session_on_retired(document: dict) -> None:
        document["training_sessions"].append(
            {
                "number": "TRN-2027-0001",
                "course_code": "OLD-COURSE",
                "scheduled_on": "2027-01-10",
                "capacity": 5,
                "status": "scheduled",
            }
        )
        document["counts"]["training_sessions"] += 1

    assert "retired" in rejected(new_session_on_retired)

    def revive_session(document: dict) -> None:
        row = document["training_sessions"][0]
        row["status"] = "scheduled"
        row["completed_on"] = ""

    assert "completed" in rejected(revive_session)

    def unmarked_completion(document: dict) -> None:
        row = document["training_enrolments"][0]
        row["status"] = "enrolled"
        row["assessment"] = ""
        row["score_percent"] = None
        row["marked_at"] = ""

    assert "unmarked" in _rejected_fresh(snapshot, unmarked_completion)

    def wrong_expiry(document: dict) -> None:
        document["training_competencies"][0]["expires_on"] = "2028-12-01"

    assert "expires" in _rejected_fresh(snapshot, wrong_expiry)


def test_snapshot_ops8_visitor_guards(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_visit(document: dict) -> None:
        row = document["visits"][0]
        row["status"] = "checked_in"
        row["checked_out_at"] = ""

    assert "checked_out" in rejected(revive_visit)

    def unapprove_company(document: dict) -> None:
        row = document["visitor_companies"][0]
        row["status"] = "pending"
        row["approved_at"] = ""

    assert "pending" in rejected(unapprove_company)

    def duplicate_person(document: dict) -> None:
        document["visits"].append(
            {
                "number": "VIS-2026-0006",
                "visitor_name": "Ben Rigger",
                "company_code": "EXPCO",
                "site_code": "NORTH",
                "host": "lee",
                "purpose": "second badge",
                "status": "checked_in",
                "expected_from": "2026-12-26T08:00:00Z",
                "expected_until": "2026-12-26T12:00:00Z",
                "checked_in_at": "2026-12-26T08:20:00Z",
                "badge_number": "B9",
                "induction_ack_at": "2026-12-26T08:15:00Z",
            }
        )
        document["counts"]["visits"] += 1

    assert "more than one visit" in _rejected_fresh(snapshot, duplicate_person)

    def badge_clash(document: dict) -> None:
        document["visits"].append(
            {
                "number": "VIS-2026-0007",
                "visitor_name": "Fay Other",
                "company_code": "EXPCO",
                "site_code": "NORTH",
                "host": "lee",
                "purpose": "badge clash",
                "status": "checked_in",
                "expected_from": "2026-12-26T08:00:00Z",
                "expected_until": "2026-12-26T12:00:00Z",
                "checked_in_at": "2026-12-26T08:20:00Z",
                "badge_number": "B2",
                "induction_ack_at": "2026-12-26T08:15:00Z",
            }
        )
        document["counts"]["visits"] += 1

    assert "badge" in _rejected_fresh(snapshot, badge_clash)


def test_snapshot_ops8_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "visits",
        "visitor_companies",
        "training_competencies",
        "training_enrolments",
        "training_sessions",
        "training_course_roles",
        "training_courses",
        "budget_revisions",
        "budget_actuals",
        "budget_lines",
        "budgets",
        "cost_centres",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="cost_centres"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="cost_centres"):
        transfer.export_csv(conn, "cost_centres")


def test_ops8_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops8(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    for error_check in (
        "budget_incoherent",
        "budget_ledger_incoherent",
        "training_course_incoherent",
        "training_session_incoherent",
        "training_competency_incoherent",
        "visitor_company_incoherent",
        "visit_incoherent",
    ):
        assert error_check not in names
    for warning_check in (
        "budget_draft_stale",
        "budget_unbudgeted_spend",
        "training_competency_expiring",
        "training_session_unmarked",
        "visit_overstay",
        "visitor_insurance_expiring",
    ):
        assert warning_check in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["budgets_alerts"]["status"] == "degraded"
    assert checks["training_alerts"]["status"] == "degraded"
    assert checks["visitors_alerts"]["status"] == "degraded"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "OPS,Operations,warehouse,active,NORTH" in transfer.export_csv(conn, "cost_centres")
    assert "VIS-2026-0001,Amy Fitter,ACME-CONTRACTOR,NORTH" in transfer.export_csv(conn, "visits")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE budget_revisions SET revision_no = 9 WHERE id = 2;
        UPDATE training_enrolments SET status = 'enrolled',
            assessment = '', score_percent = NULL, marked_at = ''
            WHERE id = 1;
        UPDATE training_competencies SET achieved_on = '2026-12-02'
            WHERE id = 1;
        UPDATE visits SET induction_ack_at = '2026-12-26T09:00:00Z' WHERE id = 2;
        UPDATE visitor_companies SET approved_at = '2026-01-05T09:00:00Z',
            status = 'pending' WHERE id = 4;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "budget_ledger_incoherent" in names
    assert "training_session_incoherent" in names
    assert "training_competency_incoherent" in names
    assert "visit_incoherent" in names
    assert "visitor_company_incoherent" in names
