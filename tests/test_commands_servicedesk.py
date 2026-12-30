"""CLI tests for the servicedesk command group."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli_helpers import run_captured, run_json
from frostline import catalog
from frostline import db as db_module
from frostline.servicedesk_schema import apply_servicedesk_schema


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_servicedesk_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    conn.close()
    return str(path)


def test_ticket_lifecycle_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    created = run_json(
        db_path,
        capsys,
        "servicedesk",
        "create",
        "ACME",
        "Pallet count mismatch",
        "--category",
        "billing",
        "--priority",
        "high",
        "--opened-at",
        "2026-01-05T09:00:00Z",
    )
    number = created["number"]
    assert created["status"] == "open"
    assert created["response_due_at"] == "2026-01-05T11:00:00Z"

    assigned = run_json(db_path, capsys, "servicedesk", "assign", number, "sam")
    assert assigned["assignee"] == "sam"
    replied = run_json(
        db_path,
        capsys,
        "servicedesk",
        "reply",
        number,
        "Checking the gate log",
        "--author",
        "sam",
        "--at",
        "2026-01-05T10:00:00Z",
    )
    assert replied["first_response_at"] == "2026-01-05T10:00:00Z"
    noted = run_json(
        db_path,
        capsys,
        "servicedesk",
        "note",
        number,
        "Gate log shows 41",
        "--at",
        "2026-01-05T11:00:00Z",
    )
    # The assign system entry is stamped at real now, so it sorts
    # after this fixed-timeline note; find the note itself.
    note_entries = [m for m in noted["messages"] if m["body"] == "Gate log shows 41"]
    assert len(note_entries) == 1
    assert note_entries[0]["kind"] == "internal"
    assert note_entries[0]["entry_at"] == "2026-01-05T11:00:00Z"

    started = run_json(db_path, capsys, "servicedesk", "start", number)
    assert started["status"] == "in_progress"
    resolved = run_json(
        db_path,
        capsys,
        "servicedesk",
        "resolve",
        number,
        "--note",
        "Credit issued",
        "--at",
        "2026-01-05T13:00:00Z",
    )
    assert resolved["status"] == "resolved"
    scored = run_json(db_path, capsys, "servicedesk", "csat", number, "5")
    assert scored["csat_score"] == 5
    closed = run_json(db_path, capsys, "servicedesk", "close", number)
    assert closed["status"] == "closed"

    listed = run_json(db_path, capsys, "servicedesk", "list", "--customer", "ACME")
    assert [row["number"] for row in listed] == [number]
    shown = run_json(db_path, capsys, "servicedesk", "show", number)
    assert shown["message_count"] == len(shown["messages"])


def test_sla_and_reports_via_cli(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    policies = run_json(db_path, capsys, "servicedesk", "sla", "list")
    assert [row["priority"] for row in policies] == ["urgent", "high", "normal", "low"]
    updated = run_json(
        db_path,
        capsys,
        "servicedesk",
        "sla",
        "set",
        "urgent",
        "--response-minutes",
        "15",
        "--resolution-minutes",
        "120",
    )
    assert updated["response_minutes"] == 15

    run_json(
        db_path,
        capsys,
        "servicedesk",
        "create",
        "ACME",
        "Freezer alarm",
        "--priority",
        "urgent",
        "--opened-at",
        "2026-01-05T09:00:00Z",
    )
    breaches = run_json(
        db_path, capsys, "servicedesk", "report", "breaches", "--as-of", "2026-01-05T12:00:00Z"
    )
    assert breaches["breach_count"] == 1
    assert breaches["response_breach_count"] == 1
    stats = run_json(
        db_path,
        capsys,
        "servicedesk",
        "report",
        "stats",
        "--from",
        "2026-01-01",
        "--to",
        "2026-01-31",
    )
    assert stats["ticket_count"] == 1
    assert stats["by_priority"]["urgent"] == 1


def test_cli_errors_are_typed(db_path: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run_captured(db_path, capsys, "servicedesk", "show", "TKT-2026-9999")
    assert code != 0
    assert "TKT-2026-9999" in err
    code, _out, _err = run_captured(db_path, capsys, "servicedesk", "create", "NOPE", "Help")
    assert code != 0
