"""Snapshot v12 completeness: scheduling, assets, service desk."""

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

# Workers, customers, and the site are earlier snapshot
# entities; a restore seeds them (and the edited SLA policy,
# which the migration seeds with defaults) before importing.
PARENTS = """
INSERT INTO sites (id, code, name, timezone, city, country,
    status, created_at) VALUES
    (1, 'NORTH', 'North depot', 'UTC', '', '', 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO customers (id, code, name, email, phone,
    billing_terms_days, credit_limit_cents, status, created_at)
    VALUES
    (1, 'ACME', 'Acme Foods', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Retail', '', '', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO labour_workers (id, code, name, role,
    hourly_rate_cents, status, note, created_at,
    status_changed_at) VALUES
    (1, 'W-1', 'Sam Picker', 'picker', 1500, 'active', '',
     '2026-01-01T00:00:00Z', ''),
    (2, 'W-2', 'Lee Loader', 'loader', 1400, 'active', '',
     '2026-01-01T00:00:00Z', '');
UPDATE service_sla_policies SET response_minutes = 15,
    resolution_minutes = 120,
    updated_at = '2026-06-01T00:00:00Z' WHERE priority = 'urgent';
"""

ENTITIES = (
    "scheduling_patterns",
    "scheduling_pattern_days",
    "scheduling_assignments",
    "scheduling_leave_requests",
    "scheduling_roster_entries",
    "scheduling_swap_requests",
    "scheduling_leave_policies",
    "scheduling_leave_ledger",
    "scheduling_coverage_requirements",
    "fixed_assets",
    "asset_revaluations",
    "service_sla_policies",
    "service_tickets",
    "service_ticket_messages",
)


def seed_ops7(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO scheduling_patterns (id, code, name,
            cycle_days, status, note, created_at, retired_at)
            VALUES
            (1, 'DAYS', 'Day rota', 7, 'active', '',
             '2026-01-01T00:00:00Z', ''),
            (2, 'NIGHTS', 'Night rota', 2, 'retired', '',
             '2025-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO scheduling_pattern_days (id, pattern_id,
            day_index, kind, start_minute, duration_minutes,
            break_minutes, role) VALUES
            (1, 1, 0, 'work', 360, 480, 30, 'picker'),
            (2, 1, 1, 'work', 360, 480, 30, 'picker'),
            (3, 1, 2, 'work', 360, 480, 30, 'picker'),
            (4, 1, 3, 'work', 360, 480, 30, 'picker'),
            (5, 1, 4, 'work', 360, 480, 30, 'picker'),
            (6, 1, 5, 'rest', 0, 0, 0, ''),
            (7, 1, 6, 'rest', 0, 0, 0, ''),
            (8, 2, 0, 'work', 1320, 480, 30, 'loader'),
            (9, 2, 1, 'rest', 0, 0, 0, '');
        INSERT INTO scheduling_assignments (id, worker_id,
            pattern_id, starts_on, ends_on, status, note,
            created_at, ended_at, ended_reason) VALUES
            (1, 1, 1, '2026-12-01', '', 'active', '',
             '2026-11-25T09:00:00Z', '', ''),
            (2, 2, 2, '2026-11-01', '2026-11-30', 'ended', '',
             '2026-10-25T09:00:00Z', '2026-12-01T09:00:00Z',
             'rota retired');
        INSERT INTO scheduling_leave_requests (id, number,
            worker_id, kind, starts_on, ends_on, minutes,
            status, reason, decided_by, decided_at,
            decision_reason, created_at) VALUES
            (1, 'LVE-2026-0001', 1, 'annual', '2026-12-24',
             '2026-12-25', 960, 'approved', 'family', 'lee',
             '2026-12-10T09:00:00Z', '',
             '2026-12-05T09:00:00Z'),
            (2, 'LVE-2026-0002', 2, 'sick', '2026-12-20',
             '2026-12-21', 960, 'pending', 'flu', '', '', '',
             '2026-12-19T09:00:00Z');
        INSERT INTO scheduling_roster_entries (id,
            assignment_id, worker_id, work_date, starts_at,
            ends_at, break_minutes, role, status,
            leave_request_id, note, created_at, cancelled_at,
            cancelled_reason) VALUES
            (1, 1, 1, '2026-12-23', '2026-12-23T06:00:00Z',
             '2026-12-23T14:00:00Z', 30, 'picker', 'scheduled',
             NULL, '', '2026-12-01T09:00:00Z', '', ''),
            (2, 1, 1, '2026-12-24', '2026-12-24T06:00:00Z',
             '2026-12-24T14:00:00Z', 30, 'picker', 'leave', 1,
             '', '2026-12-01T09:00:00Z', '', ''),
            (3, NULL, 2, '2026-12-23', '2026-12-23T06:00:00Z',
             '2026-12-23T14:00:00Z', 30, 'loader', 'scheduled',
             NULL, 'cover', '2026-12-20T09:00:00Z', '', ''),
            (4, 1, 1, '2026-12-22', '2026-12-22T06:00:00Z',
             '2026-12-22T14:00:00Z', 30, 'picker', 'cancelled',
             NULL, '', '2026-12-01T09:00:00Z',
             '2026-12-21T09:00:00Z', 'chamber closed'),
            (5, NULL, 1, '2026-12-22', '2026-12-22T06:00:00Z',
             '2026-12-22T14:00:00Z', 30, 'picker', 'scheduled',
             NULL, 'replacement', '2026-12-21T10:00:00Z', '',
             '');
        INSERT INTO scheduling_swap_requests (id, number,
            entry_id, other_entry_id, status, reason,
            decided_by, decided_at, decision_reason, created_at)
            VALUES
            (1, 'SWP-2026-0001', 1, 3, 'pending', 'dentist',
             '', '', '', '2026-12-01T10:00:00Z');
        INSERT INTO scheduling_leave_policies (id, worker_id,
            kind, minutes_per_month, cap_minutes,
            enforce_balance, status, created_at, updated_at)
            VALUES
            (1, 1, 'annual', 960, 11520, 1, 'active',
             '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO scheduling_leave_ledger (id, worker_id,
            kind, entry_kind, minutes, period,
            leave_request_id, note, actor, created_at) VALUES
            (1, 1, 'annual', 'accrual', 960, '2026-12', NULL,
             '', 'system', '2026-12-01T00:00:00Z'),
            (2, 1, 'annual', 'usage', -960, '', 1, '', 'lee',
             '2026-12-10T09:00:00Z'),
            (3, 1, 'annual', 'adjustment', 60, '', NULL,
             'overtime credit', 'lee', '2026-12-15T09:00:00Z'),
            (4, 1, 'annual', 'adjustment', 60, '', NULL,
             'overtime credit', 'lee', '2026-12-15T09:00:00Z');
        INSERT INTO scheduling_coverage_requirements (id, role,
            weekday, start_minute, required_headcount, status,
            created_at, updated_at) VALUES
            (1, 'picker', 2, 360, 2, 'active',
             '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
            (2, '', 0, 1320, 1, 'inactive',
             '2026-01-01T00:00:00Z', '2026-06-01T00:00:00Z');
        INSERT INTO fixed_assets (id, code, name, category,
            status, site_id, equipment_code, acquired_on,
            cost_cents, salvage_cents, useful_life_months,
            method, declining_rate_bp, disposed_on,
            disposal_kind, proceeds_cents, gain_loss_cents,
            disposal_note, note, created_at, updated_at) VALUES
            (1, 'FRZ-COMP-1', 'Freezer compressor',
             'refrigeration', 'active', 1, 'EQ-1',
             '2026-01-15', 1200000, 0, 120, 'straight_line',
             0, '', '', 0, NULL, '', '',
             '2026-01-15T09:00:00Z', '2026-07-01T09:00:00Z'),
            (2, 'FORK-1', 'Forklift', 'handling', 'disposed',
             1, '', '2025-01-10', 600000, 60000, 60,
             'straight_line', 0, '2026-01-20', 'sale', 500000,
             8000, '', '', '2025-01-10T09:00:00Z',
             '2026-01-20T09:00:00Z'),
            (3, 'OLD-1', 'Label printer', 'it', 'active', NULL,
             '', '2020-01-01', 36000, 0, 36, 'straight_line',
             0, '', '', 0, NULL, '', '',
             '2020-01-01T09:00:00Z', '2020-01-01T09:00:00Z');
        INSERT INTO asset_revaluations (id, asset_id,
            revalued_on, previous_book_cents, new_book_cents,
            delta_cents, remaining_life_months, reason,
            created_at) VALUES
            (1, 1, '2026-07-01', 1140000, 1254000, 114000, 114,
             'market value', '2026-07-01T09:00:00Z');
        INSERT INTO service_tickets (id, number, customer_id,
            category, priority, status, subject, description,
            channel, requester_name, requester_email, assignee,
            opened_at, first_response_at, response_due_at,
            resolution_due_at, resolved_at, resolution_note,
            closed_at, reopened_count, csat_score,
            csat_comment, csat_at, created_at, updated_at)
            VALUES
            (1, 'TKT-2026-0001', 1, 'billing', 'high', 'closed',
             'Invoice total wrong', '', 'email', 'A. Buyer',
             'buyer@acme.example', 'sam',
             '2026-12-01T09:00:00Z', '2026-12-01T09:30:00Z',
             '2026-12-01T11:00:00Z', '2026-12-01T17:00:00Z',
             '2026-12-01T15:00:00Z', 'credited',
             '2026-12-02T09:00:00Z', 0, 5, 'fast',
             '2026-12-02T10:00:00Z', '2026-12-01T09:00:00Z',
             '2026-12-02T10:00:00Z'),
            (2, 'TKT-2026-0002', 2, 'delivery', 'urgent',
             'open', 'Pallet missing', '', 'phone', '', '', '',
             '2026-12-20T09:00:00Z', '',
             '2026-12-20T09:15:00Z', '2026-12-20T11:00:00Z',
             '', '', '', 0, NULL, '', '',
             '2026-12-20T09:00:00Z', '2026-12-20T09:00:00Z'),
            (3, 'TKT-2026-0003', 1, 'stock', 'normal',
             'waiting', 'Count mismatch', '', 'portal', '', '',
             'lee', '2026-12-08T09:00:00Z',
             '2026-12-08T10:00:00Z', '2026-12-08T17:00:00Z',
             '2026-12-09T09:00:00Z', '', '', '', 1, NULL, '',
             '', '2026-12-08T09:00:00Z',
             '2026-12-10T09:00:00Z');
        INSERT INTO service_ticket_messages (id, ticket_id,
            kind, author_role, author, body, entry_at,
            created_at) VALUES
            (1, 1, 'system', 'system', '', 'Ticket opened.',
             '2026-12-01T09:00:00Z', '2026-12-01T09:00:00Z'),
            (2, 1, 'public', 'agent', 'sam',
             'Checking the invoice.', '2026-12-01T09:30:00Z',
             '2026-12-01T09:30:00Z'),
            (3, 1, 'internal', 'agent', 'sam', 'Rate card stale.',
             '2026-12-01T10:00:00Z', '2026-12-01T10:00:00Z'),
            (4, 1, 'internal', 'agent', 'sam', 'Rate card stale.',
             '2026-12-01T10:00:00Z', '2026-12-01T10:00:00Z'),
            (5, 1, 'system', 'system', '',
             'Status changed from resolved to closed.',
             '2026-12-02T09:00:00Z', '2026-12-02T09:00:00Z'),
            (6, 3, 'public', 'agent', 'lee', 'Recounting.',
             '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v12_round_trip_ops7(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("scheduling_patterns", 2),
        ("scheduling_pattern_days", 9),
        ("scheduling_assignments", 2),
        ("scheduling_leave_requests", 2),
        ("scheduling_roster_entries", 5),
        ("scheduling_swap_requests", 1),
        ("scheduling_leave_policies", 1),
        ("scheduling_leave_ledger", 4),
        ("scheduling_coverage_requirements", 2),
        ("fixed_assets", 3),
        ("asset_revaluations", 1),
        ("service_sla_policies", 4),
        ("service_tickets", 3),
        ("service_ticket_messages", 6),
    ):
        assert snapshot["counts"][entity] == count, entity
    entry = snapshot["scheduling_roster_entries"][0]
    assert entry["worker_code"] in ("W-1", "W-2")
    asset = snapshot["fixed_assets"][0]
    assert asset["site_code"] == "NORTH"

    fresh = db_module.connect(":memory:")
    try:
        fresh.executescript(PARENTS)
        fresh.commit()
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["scheduling_patterns"]["created"] == 2
        assert summary["counts"]["scheduling_roster_entries"]["created"] == 5
        assert summary["counts"]["scheduling_leave_ledger"]["created"] == 4
        assert summary["counts"]["fixed_assets"]["created"] == 3
        assert summary["counts"]["service_tickets"]["created"] == 3
        assert summary["counts"]["service_ticket_messages"]["created"] == 6
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["scheduling_leave_ledger"]["updated"] == 4
        assert converged["counts"]["service_ticket_messages"]["updated"] == 6
        assert converged["counts"]["service_sla_policies"]["updated"] == 4

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["scheduling_patterns"]["skipped"] == 2
        assert skipped["counts"]["fixed_assets"]["skipped"] == 3
    finally:
        fresh.close()


def test_snapshot_v11_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 11,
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


def test_snapshot_ops7_scheduling_guards(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_pattern(document: dict) -> None:
        row = next(r for r in document["scheduling_patterns"] if r["code"] == "NIGHTS")
        row["status"] = "active"
        row["retired_at"] = ""

    assert "retired" in rejected(revive_pattern)

    def rewrite_retired_day(document: dict) -> None:
        row = next(
            r
            for r in document["scheduling_pattern_days"]
            if r["pattern_code"] == "NIGHTS" and r["day_index"] == 0
        )
        row["duration_minutes"] = 240

    assert "children cannot be rewritten" in rejected(rewrite_retired_day)

    def new_assignment_on_retired(document: dict) -> None:
        document["scheduling_assignments"].append(
            {
                "worker_code": "W-1",
                "pattern_code": "NIGHTS",
                "starts_on": "2027-01-01",
                "status": "active",
            }
        )
        document["counts"]["scheduling_assignments"] += 1

    assert "takes no new assignments" in rejected(new_assignment_on_retired)

    def drop_pattern_day(document: dict) -> None:
        document["scheduling_pattern_days"] = [
            r
            for r in document["scheduling_pattern_days"]
            if not (r["pattern_code"] == "DAYS" and r["day_index"] == 6)
        ]
        document["counts"]["scheduling_pattern_days"] -= 1

    assert "day rows" in _rejected_fresh(snapshot, drop_pattern_day)

    def unapprove_leave(document: dict) -> None:
        row = document["scheduling_leave_requests"][0]
        row["status"] = "pending"
        row["decided_at"] = ""

    assert "marked leave" in _rejected_fresh(snapshot, unapprove_leave)


def test_snapshot_ops7_asset_guards(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_asset(document: dict) -> None:
        row = next(r for r in document["fixed_assets"] if r["code"] == "FORK-1")
        row["status"] = "active"
        row["disposed_on"] = ""
        row["disposal_kind"] = ""
        row["gain_loss_cents"] = None

    assert "disposed" in rejected(revive_asset)

    def new_revaluation_under_disposed(document: dict) -> None:
        document["asset_revaluations"].append(
            {
                "asset_code": "FORK-1",
                "revalued_on": "2026-01-01",
                "previous_book_cents": 492000,
                "new_book_cents": 500000,
                "delta_cents": 8000,
                "reason": "late valuation",
            }
        )
        document["counts"]["asset_revaluations"] += 1

    assert "children cannot be added" in rejected(new_revaluation_under_disposed)

    def wrong_previous_book(document: dict) -> None:
        row = document["asset_revaluations"][0]
        row["previous_book_cents"] = 1000000
        row["delta_cents"] = row["new_book_cents"] - 1000000

    assert "previous book" in _rejected_fresh(snapshot, wrong_previous_book)

    def wrong_gain_loss(document: dict) -> None:
        row = next(r for r in document["fixed_assets"] if r["code"] == "FORK-1")
        row["gain_loss_cents"] = 999999

    assert "gain/loss" in _rejected_fresh(snapshot, wrong_gain_loss)


def test_snapshot_ops7_servicedesk_guards(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def revive_ticket(document: dict) -> None:
        row = document["service_tickets"][0]
        row["status"] = "in_progress"
        row["resolved_at"] = ""
        row["closed_at"] = ""

    assert "closed" in rejected(revive_ticket)

    def new_message_under_closed(document: dict) -> None:
        document["service_ticket_messages"].append(
            {
                "ticket_number": "TKT-2026-0001",
                "kind": "public",
                "author_role": "agent",
                "author": "sam",
                "body": "One more thing.",
                "entry_at": "2026-12-03T09:00:00Z",
                "created_at": "2026-12-03T09:00:00Z",
            }
        )
        document["counts"]["service_ticket_messages"] += 1

    assert "children cannot be added" in rejected(new_message_under_closed)

    def wrong_first_response(document: dict) -> None:
        document["service_tickets"][0]["first_response_at"] = "2026-12-01T09:15:00Z"

    assert "first response" in _rejected_fresh(snapshot, wrong_first_response)

    def inverted_sla(document: dict) -> None:
        row = next(r for r in document["service_sla_policies"] if r["priority"] == "urgent")
        row["resolution_minutes"] = 5

    assert "resolution target" in rejected(inverted_sla)


def test_snapshot_ops7_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "service_ticket_messages",
        "service_tickets",
        "service_sla_policies",
        "asset_revaluations",
        "fixed_assets",
        "scheduling_coverage_requirements",
        "scheduling_leave_ledger",
        "scheduling_leave_policies",
        "scheduling_swap_requests",
        "scheduling_roster_entries",
        "scheduling_leave_requests",
        "scheduling_assignments",
        "scheduling_pattern_days",
        "scheduling_patterns",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="scheduling_patterns"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="scheduling_patterns"):
        transfer.export_csv(conn, "scheduling_patterns")


def test_ops7_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops7(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    for error_check in (
        "scheduling_pattern_incoherent",
        "scheduling_entry_incoherent",
        "scheduling_request_incoherent",
        "asset_incoherent",
        "asset_revaluation_incoherent",
        "servicedesk_ticket_incoherent",
        "servicedesk_message_incoherent",
    ):
        assert error_check not in names
    for warning_check in (
        "scheduling_leave_pending",
        "scheduling_swap_stale",
        "asset_past_useful_life",
        "servicedesk_sla_breach",
        "servicedesk_waiting_stale",
    ):
        assert warning_check in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["scheduling_alerts"]["status"] == "degraded"
    assert checks["assets_alerts"]["status"] == "degraded"
    assert checks["servicedesk_alerts"]["status"] == "degraded"

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
    assert "DAYS,Day rota,7,active" in transfer.export_csv(conn, "scheduling_patterns")
    assert "TKT-2026-0001,ACME,billing,high,closed" in transfer.export_csv(conn, "service_tickets")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        DELETE FROM scheduling_pattern_days WHERE id = 7;
        UPDATE asset_revaluations SET revalued_on = '2025-12-01' WHERE id = 1;
        UPDATE service_tickets
            SET first_response_at = '2026-12-01T09:15:00Z'
            WHERE id = 1;
        UPDATE scheduling_leave_requests SET status = 'pending',
            decided_at = '' WHERE id = 1;
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "scheduling_pattern_incoherent" in names
    assert "asset_revaluation_incoherent" in names
    assert "servicedesk_message_incoherent" in names
    assert "scheduling_entry_incoherent" in names
