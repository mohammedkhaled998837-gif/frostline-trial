"""Snapshot v14 completeness: permits, documents, risks.

Seed and round-trip tests; guards, missing tables, and
doctor/health/CSV live in test_interchange_ops9_guards.py.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from frostline import db as db_module
from frostline import interchange

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

# The site, chamber, and workers are earlier snapshot entities; a
# restore seeds them before importing.
PARENTS = """
INSERT INTO sites (id, code, name, timezone, city, country,
    status, created_at) VALUES
    (1, 'NORTH', 'North depot', 'UTC', '', '', 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO chambers (id, code, name, kind, temp_min_milli,
    temp_max_milli, target_milli, status, created_at, site_id)
    VALUES (1, 'FRZ-1', 'Freezer 1', 'freezer', -25000, -18000,
     -22000, 'active', '2026-01-01T00:00:00Z', 1);
INSERT INTO labour_workers (id, code, name, role,
    hourly_rate_cents, status, note, created_at,
    status_changed_at) VALUES
    (1, 'W-1', 'Sam Picker', 'picker', 1500, 'active', '',
     '2026-01-01T00:00:00Z', ''),
    (2, 'W-2', 'Lee Loader', 'loader', 1400, 'active', '',
     '2026-01-01T00:00:00Z', '');
"""

ENTITIES = (
    "permits",
    "permit_hazards",
    "permit_controls",
    "permit_isolations",
    "permit_events",
    "document_retention_policies",
    "documents",
    "document_versions",
    "document_acknowledgements",
    "risks",
    "risk_controls",
    "risk_actions",
    "risk_reviews",
)


def seed_ops9(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO permits (id, number, permit_type, site_id,
            chamber_id, location_detail, work_description, issuer,
            acceptor, status, valid_from, valid_until, issued_at,
            accepted_at, suspended_at, suspension_reason,
            closed_at, closed_by, handback_note, cancel_reason,
            created_at, updated_at) VALUES
            (1, 'PTW-2026-0001', 'hot_work', 1, 1, 'evaporator',
             'weld bracket', 'lee', 'sam', 'active',
             '2026-12-26T08:00:00Z', '2026-12-27T08:00:00Z',
             '2026-12-26T07:00:00Z', '2026-12-26T07:30:00Z',
             '', '', '', '', '', '',
             '2026-12-25T09:00:00Z', '2026-12-26T07:30:00Z'),
            (2, 'PTW-2026-0002', 'confined_space', 1, 1, 'pit',
             'inspect drain', 'lee', 'pat', 'closed',
             '2026-12-20T08:00:00Z', '2026-12-21T08:00:00Z',
             '2026-12-20T07:00:00Z', '2026-12-20T07:30:00Z',
             '', '', '2026-12-20T15:00:00Z', 'pat',
             'area clear', '',
             '2026-12-19T09:00:00Z', '2026-12-20T15:00:00Z'),
            (3, 'PTW-2026-0003', 'electrical', 1, NULL, 'panel',
             'swap breaker', 'lee', 'sam', 'cancelled',
             '2026-12-22T08:00:00Z', '2026-12-22T16:00:00Z',
             '', '', '', '', '', '', '', 'parts delayed',
             '2026-12-21T09:00:00Z', '2026-12-21T12:00:00Z'),
            (4, 'PTW-2026-0004', 'cold_room_entry', 1, NULL,
             'antechamber', 'stocktake', 'lee', 'pat', 'issued',
             '2026-12-24T08:00:00Z', '2026-12-25T08:00:00Z',
             '2026-12-24T07:00:00Z', '', '', '', '', '', '', '',
             '2026-12-23T09:00:00Z', '2026-12-24T07:00:00Z'),
            (5, 'PTW-2026-0005', 'working_at_height', 1, NULL,
             'roof', 'clear gutter', 'lee', 'sam', 'draft',
             '2026-12-28T08:00:00Z', '2026-12-28T16:00:00Z',
             '', '', '', '', '', '', '', '',
             '2026-12-26T09:00:00Z', '2026-12-26T09:00:00Z');
        INSERT INTO permit_hazards (id, permit_id, description,
            risk_level, created_at) VALUES
            (1, 1, 'flammable packaging', 'high',
             '2026-12-25T09:05:00Z'),
            (2, 1, 'flammable packaging', 'high',
             '2026-12-25T09:05:00Z'),
            (3, 1, 'welding fumes', 'medium',
             '2026-12-25T09:06:00Z'),
            (4, 2, 'oxygen depletion', 'high',
             '2026-12-19T09:05:00Z'),
            (5, 4, 'cold stress', 'medium',
             '2026-12-23T09:05:00Z');
        INSERT INTO permit_controls (id, permit_id, description,
            confirmed_at, confirmed_by, created_at) VALUES
            (1, 1, 'area cleared', '2026-12-26T06:50:00Z',
             'lee', '2026-12-25T09:10:00Z'),
            (2, 1, 'fire watch posted', '2026-12-26T06:55:00Z',
             'lee', '2026-12-25T09:11:00Z'),
            (3, 2, 'gas test passed', '2026-12-20T06:50:00Z',
             'lee', '2026-12-19T09:10:00Z'),
            (4, 4, 'buddy system', '2026-12-24T06:50:00Z',
             'lee', '2026-12-23T09:10:00Z');
        INSERT INTO permit_isolations (id, permit_id, point,
            method, lock_reference, isolated_at, isolated_by,
            restored_at, restored_by, created_at) VALUES
            (1, 1, 'evaporator fan', 'lockout', 'L-1',
             '2026-12-26T07:10:00Z', 'sam', '', '',
             '2026-12-25T09:15:00Z'),
            (2, 1, 'sprinkler valve', 'valve_closed', '',
             '2026-12-26T07:12:00Z', 'sam',
             '2026-12-26T07:20:00Z', 'sam',
             '2026-12-25T09:16:00Z'),
            (3, 2, 'drain pump', 'lockout', 'L-2',
             '2026-12-20T07:10:00Z', 'pat',
             '2026-12-20T14:50:00Z', 'pat',
             '2026-12-19T09:15:00Z');
        INSERT INTO permit_events (id, permit_id, kind, at,
            actor_name, note) VALUES
            (1, 1, 'created', '2026-12-25T09:00:00Z', 'lee', ''),
            (2, 1, 'issued', '2026-12-26T07:00:00Z', 'lee', ''),
            (3, 1, 'accepted', '2026-12-26T07:30:00Z', 'sam', ''),
            (4, 2, 'created', '2026-12-19T09:00:00Z', 'lee', ''),
            (5, 2, 'issued', '2026-12-20T07:00:00Z', 'lee', ''),
            (6, 2, 'accepted', '2026-12-20T07:30:00Z', 'pat', ''),
            (7, 2, 'closed', '2026-12-20T15:00:00Z', 'pat',
             'area clear');
        INSERT INTO document_retention_policies (id, category,
            retention_years, disposition_action, description,
            created_at, updated_at) VALUES
            (1, 'PROCEDURE', 5, 'destroy', '',
             '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
            (2, 'CERTIFICATE', 2, 'archive', '',
             '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO documents (id, number, title, category,
            owner, site_id, status, current_version,
            review_interval_months, effective_date,
            review_due_date, approved_at, approved_by,
            obsolete_date, obsolete_reason, legal_hold,
            legal_hold_reason, legal_hold_at, disposed_date,
            disposition_method, disposed_by, created_at,
            updated_at) VALUES
            (1, 'DOC-2026-0001', 'Receiving procedure',
             'PROCEDURE', 'lee', 1, 'approved', 2, 12,
             '2026-01-15', '2027-01-15',
             '2026-01-10T09:00:00Z', 'sam', '', '', 0, '', '',
             '', '', '', '2025-12-01T09:00:00Z',
             '2026-01-10T09:00:00Z'),
            (2, 'DOC-2025-0002', 'Calibration certificate',
             'CERTIFICATE', 'lee', NULL, 'obsolete', 1, 12,
             '2022-01-10', '2023-01-10',
             '2022-01-05T09:00:00Z', 'sam', '2023-01-10',
             'superseded', 0, '', '', '2025-02-01', 'archive',
             'lee', '2022-01-01T09:00:00Z',
             '2025-02-01T09:00:00Z'),
            (3, 'DOC-2020-0003', 'Old picking procedure',
             'PROCEDURE', 'lee', NULL, 'obsolete', 1, 12,
             '2019-06-01', '2020-06-01',
             '2019-05-20T09:00:00Z', 'sam', '2020-06-01',
             'replaced', 0, '', '', '', '', '',
             '2019-05-01T09:00:00Z', '2020-06-01T09:00:00Z'),
            (4, 'DOC-2026-0004', 'Incident report draft',
             'PROCEDURE', 'sam', 1, 'draft', 1, 12, '', '',
             '', '', '', '', 1, 'insurance claim',
             '2026-12-20T09:00:00Z', '', '', '',
             '2026-12-18T09:00:00Z', '2026-12-20T09:00:00Z'),
            (5, 'DOC-2024-0005', 'Forklift procedure',
             'PROCEDURE', 'lee', 1, 'approved', 1, 12,
             '2024-03-01', '2025-03-01',
             '2024-02-20T09:00:00Z', 'sam', '', '', 0, '', '',
             '', '', '', '2024-02-01T09:00:00Z',
             '2024-02-20T09:00:00Z');
        INSERT INTO document_versions (id, document_id,
            version_no, change_summary, author, created_at,
            superseded_at) VALUES
            (1, 1, 1, 'first issue', 'lee',
             '2025-12-01T09:00:00Z', '2026-01-02T09:00:00Z'),
            (2, 1, 2, 'temperature checks', 'lee',
             '2026-01-02T09:00:00Z', ''),
            (3, 2, 1, 'first issue', 'lee',
             '2022-01-01T09:00:00Z', ''),
            (4, 3, 1, 'first issue', 'lee',
             '2019-05-01T09:00:00Z', ''),
            (5, 4, 1, 'first draft', 'sam',
             '2026-12-18T09:00:00Z', ''),
            (6, 5, 1, 'first issue', 'lee',
             '2024-02-01T09:00:00Z', '');
        INSERT INTO document_acknowledgements (id, document_id,
            version_no, worker_id, required_at,
            acknowledged_at) VALUES
            (1, 1, 1, 1, '2026-01-15T09:00:00Z',
             '2026-01-16T09:00:00Z'),
            (2, 1, 2, 1, '2026-01-15T09:00:00Z',
             '2026-01-16T09:00:00Z'),
            (3, 1, 2, 2, '2026-01-15T09:00:00Z', ''),
            (4, 5, 1, 1, '2024-03-01T09:00:00Z',
             '2024-03-02T09:00:00Z');
        INSERT INTO risks (id, number, category, status, title,
            description, cause, consequence, site_id,
            chamber_id, owner, identified_by, identified_on,
            inherent_likelihood, inherent_impact,
            inherent_score, residual_likelihood,
            residual_impact, residual_score,
            review_interval_days, last_reviewed_on,
            next_review_date, accepted_by, accepted_at,
            acceptance_note, closed_at, closure_note,
            created_at, updated_at) VALUES
            (1, 'RSK-2026-0001', 'temperature', 'treating',
             'Freezer failure', '', 'compressor age',
             'stock loss', 1, 1, 'lee', 'sam', '2026-11-01',
             4, 5, 20, 2, 5, 10, 90, '2026-12-01',
             '2027-03-01', '', '', '', '', '',
             '2026-11-01T09:00:00Z', '2026-12-01T09:00:00Z'),
            (2, 'RSK-2026-0002', 'safety', 'identified',
             'Forklift collision', '', 'blind corner',
             'injury', 1, NULL, 'sam', 'lee', '2026-11-15',
             5, 4, 20, NULL, NULL, NULL, 30, '',
             '2026-12-01', '', '', '', '', '',
             '2026-11-15T09:00:00Z', '2026-11-15T09:00:00Z'),
            (3, 'RSK-2025-0003', 'equipment', 'closed',
             'Door seal leak', '', 'wear', 'energy waste',
             1, 1, 'lee', 'lee', '2025-04-01',
             2, 3, 6, 1, 3, 3, 90, '2025-06-01',
             '2025-09-01', '', '', '',
             '2025-06-15T09:00:00Z', 'seal replaced',
             '2025-04-01T09:00:00Z', '2025-06-15T09:00:00Z'),
            (4, 'RSK-2026-0004', 'compliance', 'accepted',
             'Label language', '', 'import stock',
             'relabelling', NULL, NULL, 'sam', 'sam',
             '2026-09-01', 3, 3, 9, 2, 2, 4, 90,
             '2026-10-01', '2027-01-01', 'lee',
             '2026-10-05T09:00:00Z', 'low exposure', '', '',
             '2026-09-01T09:00:00Z', '2026-10-05T09:00:00Z');
        INSERT INTO risk_controls (id, risk_id, description,
            kind, effectiveness, status, owner, created_at,
            updated_at) VALUES
            (1, 1, 'temperature alarms', 'detective',
             'effective', 'active', 'lee',
             '2026-11-02T09:00:00Z', '2026-11-02T09:00:00Z'),
            (2, 1, 'backup compressor', 'preventive',
             'untested', 'planned', 'lee',
             '2026-11-03T09:00:00Z', '2026-11-03T09:00:00Z'),
            (3, 2, 'pedestrian walkways', 'preventive',
             'untested', 'active', 'sam',
             '2026-11-16T09:00:00Z', '2026-11-16T09:00:00Z'),
            (4, 3, 'seal inspection', 'detective', 'partial',
             'retired', 'lee', '2025-04-02T09:00:00Z',
             '2025-06-15T09:00:00Z');
        INSERT INTO risk_actions (id, risk_id, description,
            owner, due_date, target_likelihood, target_impact,
            status, completed_at, completion_note,
            cancel_reason, created_at, updated_at) VALUES
            (1, 1, 'fit backup compressor', 'lee',
             '2026-12-20', 1, 5, 'in_progress', '', '', '',
             '2026-11-05T09:00:00Z', '2026-11-20T09:00:00Z'),
            (2, 1, 'test alarm escalation', 'sam',
             '2026-11-30', NULL, NULL, 'completed',
             '2026-11-28T09:00:00Z', 'passed', '',
             '2026-11-05T09:00:00Z', '2026-11-28T09:00:00Z'),
            (3, 3, 'replace door seal', 'lee', '2025-06-01',
             1, 3, 'completed', '2025-05-30T09:00:00Z',
             'done', '', '2025-04-05T09:00:00Z',
             '2025-05-30T09:00:00Z');
        INSERT INTO risk_reviews (id, risk_id, kind, likelihood,
            impact, score, reviewer, note, reviewed_on,
            next_review_date, created_at) VALUES
            (1, 1, 'assessment', 3, 5, 15, 'lee', '',
             '2026-11-05', '2027-02-03',
             '2026-11-05T09:00:00Z'),
            (2, 1, 'review', 2, 5, 10, 'lee', 'alarms live',
             '2026-12-01', '2027-03-01',
             '2026-12-01T09:00:00Z'),
            (3, 3, 'assessment', 2, 3, 6, 'lee', '',
             '2025-05-01', '2025-07-30',
             '2025-05-01T09:00:00Z'),
            (4, 3, 'review', 1, 3, 3, 'lee', '',
             '2025-06-01', '2025-09-01',
             '2025-06-01T09:00:00Z'),
            (5, 4, 'assessment', 2, 2, 4, 'sam', '',
             '2026-10-01', '2027-01-01',
             '2026-10-01T09:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v14_round_trip_ops9(conn: sqlite3.Connection) -> None:
    seed_ops9(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("permits", 5),
        ("permit_hazards", 5),
        ("permit_controls", 4),
        ("permit_isolations", 3),
        ("permit_events", 7),
        ("document_retention_policies", 2),
        ("documents", 5),
        ("document_versions", 6),
        ("document_acknowledgements", 4),
        ("risks", 4),
        ("risk_controls", 4),
        ("risk_actions", 3),
        ("risk_reviews", 5),
    ):
        assert snapshot["counts"][entity] == count, entity
    permit = next(r for r in snapshot["permits"] if r["number"] == "PTW-2026-0001")
    assert permit["chamber_code"] == "FRZ-1"
    document = next(r for r in snapshot["documents"] if r["number"] == "DOC-2026-0001")
    assert document["site_code"] == "NORTH"
    risk = next(r for r in snapshot["risks"] if r["number"] == "RSK-2026-0001")
    assert risk["chamber_code"] == "FRZ-1"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["permits"]["created"] == 5
        assert summary["counts"]["permit_hazards"]["created"] == 5
        assert summary["counts"]["documents"]["created"] == 5
        assert summary["counts"]["risks"]["created"] == 4
        assert summary["counts"]["risk_reviews"]["created"] == 5
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["permit_hazards"]["updated"] == 5
        assert converged["counts"]["document_versions"]["updated"] == 6
        assert converged["counts"]["risk_reviews"]["updated"] == 5

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["permits"]["skipped"] == 5
        assert skipped["counts"]["risks"]["skipped"] == 4
    finally:
        fresh.close()


def test_snapshot_v13_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 13,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0
