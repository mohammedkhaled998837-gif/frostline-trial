"""Service tests for the customer service desk."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import servicedesk, servicedesk_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.servicedesk_schema import apply_servicedesk_schema
from helpers import seed_customer

OPENED = "2026-01-05T09:00:00Z"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_servicedesk_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    seed_customer(conn, "GONE", status="closed")
    yield conn


def open_ticket(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "customer_code": "ACME",
        "subject": "Pallet count mismatch",
        "category": "billing",
        "priority": "high",
        "opened_at": OPENED,
    }
    defaults.update(kwargs)
    return servicedesk.create_ticket(conn, **defaults)  # type: ignore[arg-type]


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    seed_customer(conn, "ACME")
    for table in ("service_ticket_messages", "service_tickets", "service_sla_policies"):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError, match="service desk tables are missing"):
        servicedesk.create_ticket(conn, customer_code="ACME", subject="Help")
    apply_servicedesk_schema(conn)
    apply_servicedesk_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE service_ticket_messages")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_servicedesk_schema(conn)


def test_create_stamps_sla_deadlines_from_policy(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    assert str(ticket["number"]).startswith("TKT-")
    assert ticket["status"] == "open"
    assert ticket["customer_code"] == "ACME"
    # high: 120 response minutes, 480 resolution minutes from 09:00.
    assert ticket["response_due_at"] == "2026-01-05T11:00:00Z"
    assert ticket["resolution_due_at"] == "2026-01-05T17:00:00Z"
    assert ticket["first_response_at"] == ""
    kinds = [message["kind"] for message in ticket["messages"]]  # type: ignore[union-attr]
    assert kinds == ["system"]


def test_create_with_assignee_starts_in_progress(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn, assignee="sam")
    assert ticket["status"] == "in_progress"
    assert ticket["assignee"] == "sam"


def test_create_refuses_closed_customer_and_bad_input(sconn: sqlite3.Connection) -> None:
    with pytest.raises(StateError, match="closed"):
        open_ticket(sconn, customer_code="GONE")
    with pytest.raises(NotFoundError):
        open_ticket(sconn, customer_code="NOPE")
    with pytest.raises(ValidationError):
        open_ticket(sconn, priority="whenever")
    with pytest.raises(ValidationError):
        open_ticket(sconn, subject="  ")
    with pytest.raises(ValidationError):
        open_ticket(sconn, requester_email="not-an-email")
    with pytest.raises(ValidationError):
        open_ticket(sconn, opened_at="2999-01-01T00:00:00Z")


def test_sla_policy_edit_affects_only_new_tickets(sconn: sqlite3.Connection) -> None:
    before = open_ticket(sconn)
    servicedesk.set_sla_policy(sconn, "high", response_minutes=60, resolution_minutes=300)
    after = open_ticket(sconn, subject="Second ticket")
    assert before["response_due_at"] == "2026-01-05T11:00:00Z"
    assert after["response_due_at"] == "2026-01-05T10:00:00Z"
    assert after["resolution_due_at"] == "2026-01-05T14:00:00Z"
    policies = {row["priority"]: row for row in servicedesk.list_sla_policies(sconn)}
    assert policies["urgent"]["response_minutes"] == 30
    assert policies["high"]["resolution_minutes"] == 300
    with pytest.raises(ValidationError, match="shorter"):
        servicedesk.set_sla_policy(sconn, "high", response_minutes=300, resolution_minutes=60)
    with pytest.raises(ValidationError):
        servicedesk.set_sla_policy(sconn, "high", response_minutes=0, resolution_minutes=60)


def test_first_response_only_from_public_agent_message(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    servicedesk.add_message(
        sconn,
        number,
        body="Looking into it",
        kind="internal",
        author="sam",
        entry_at="2026-01-05T09:30:00Z",
    )
    servicedesk.add_message(
        sconn,
        number,
        body="Any news?",
        author="Jo",
        author_role="customer",
        entry_at="2026-01-05T09:45:00Z",
    )
    record = servicedesk.get_ticket(sconn, number)
    assert record["first_response_at"] == ""
    servicedesk.add_message(
        sconn,
        number,
        body="Checking the gate log now",
        author="sam",
        entry_at="2026-01-05T10:15:00Z",
    )
    servicedesk.add_message(
        sconn, number, body="Found it", author="sam", entry_at="2026-01-05T10:40:00Z"
    )
    record = servicedesk.get_ticket(sconn, number)
    assert record["first_response_at"] == "2026-01-05T10:15:00Z"
    with pytest.raises(ValidationError, match="internal"):
        servicedesk.add_message(
            sconn, number, body="secret", kind="internal", author_role="customer"
        )
    with pytest.raises(ValidationError, match="precede"):
        servicedesk.add_message(sconn, number, body="early", entry_at="2026-01-05T08:00:00Z")


def test_workflow_transitions_and_guards(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    with pytest.raises(StateError, match="cannot close"):
        servicedesk.close_ticket(sconn, number)
    assert servicedesk.start_ticket(sconn, number)["status"] == "in_progress"
    assert servicedesk.wait_ticket(sconn, number)["status"] == "waiting"
    assert servicedesk.start_ticket(sconn, number)["status"] == "in_progress"
    resolved = servicedesk.resolve_ticket(
        sconn, number, resolution_note="Credit issued", resolved_at="2026-01-05T16:00:00Z"
    )
    assert resolved["status"] == "resolved"
    assert resolved["resolved_at"] == "2026-01-05T16:00:00Z"
    with pytest.raises(StateError, match="cannot be assigned"):
        servicedesk.assign_ticket(sconn, number, assignee="lee")
    assert servicedesk.close_ticket(sconn, number)["status"] == "closed"
    with pytest.raises(StateError, match="closed"):
        servicedesk.add_message(sconn, number, body="hello?")


def test_customer_reply_reopens_resolved_ticket(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn, assignee="sam")
    number = str(ticket["number"])
    servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T12:00:00Z")
    record = servicedesk.add_message(
        sconn,
        number,
        body="Still wrong",
        author="Jo",
        author_role="customer",
        entry_at="2026-01-05T13:00:00Z",
    )
    assert record["status"] == "in_progress"  # assignee kept
    assert record["resolved_at"] == ""
    assert record["reopened_count"] == 1


def test_reopen_closed_ticket_clears_stamps(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T12:00:00Z")
    servicedesk.close_ticket(sconn, number)
    record = servicedesk.reopen_ticket(sconn, number, reason="Customer called back")
    assert record["status"] == "open"  # never assigned
    assert record["closed_at"] == ""
    assert record["reopened_count"] == 1
    with pytest.raises(StateError, match="cannot be reopened"):
        servicedesk.reopen_ticket(sconn, number)


def test_priority_change_recomputes_deadlines(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn, priority="normal")
    number = str(ticket["number"])
    assert ticket["resolution_due_at"] == "2026-01-06T09:00:00Z"
    record = servicedesk.set_priority(sconn, number, priority="urgent")
    assert record["response_due_at"] == "2026-01-05T09:30:00Z"
    assert record["resolution_due_at"] == "2026-01-05T13:00:00Z"


def test_assign_and_unassign(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    assert servicedesk.assign_ticket(sconn, number, assignee="lee")["assignee"] == "lee"
    assert servicedesk.assign_ticket(sconn, number, assignee="")["assignee"] == ""
    rows = servicedesk.list_tickets(sconn, assignee="lee")
    assert rows == []


def test_csat_once_after_resolution(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    with pytest.raises(StateError, match="CSAT"):
        servicedesk.record_csat(sconn, number, score=5)
    servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T12:00:00Z")
    record = servicedesk.record_csat(sconn, number, score=4, comment="Good")
    assert record["csat_score"] == 4
    with pytest.raises(ConflictError, match="already has"):
        servicedesk.record_csat(sconn, number, score=5)
    with pytest.raises(ValidationError):
        servicedesk.record_csat(sconn, number, score=6)


def test_list_filters(sconn: sqlite3.Connection) -> None:
    open_ticket(sconn)
    open_ticket(
        sconn,
        customer_code="BETA",
        subject="Late truck",
        category="delivery",
        priority="low",
        assignee="sam",
    )
    assert len(servicedesk.list_tickets(sconn)) == 2
    assert len(servicedesk.list_tickets(sconn, customer_code="BETA")) == 1
    assert len(servicedesk.list_tickets(sconn, status="in_progress")) == 1
    assert len(servicedesk.list_tickets(sconn, search="truck")) == 1
    assert len(servicedesk.list_tickets(sconn, priority="high")) == 1


def test_breach_report(sconn: sqlite3.Connection) -> None:
    breached = open_ticket(sconn)  # high, due 11:00 / 17:00, no reply
    answered = open_ticket(sconn, subject="Answered", priority="urgent")
    servicedesk.add_message(
        sconn,
        str(answered["number"]),
        body="On it",
        author="sam",
        entry_at="2026-01-05T09:10:00Z",
    )
    late = open_ticket(sconn, subject="Resolved late")
    servicedesk.resolve_ticket(sconn, str(late["number"]), resolved_at="2026-01-05T19:00:00Z")
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-05T18:00:00Z")
    numbers = [row["number"] for row in report["breaches"]]  # type: ignore[union-attr]
    assert breached["number"] in numbers
    assert answered["number"] in numbers  # resolution due 13:00, still open
    assert report["response_breach_count"] == 1
    assert report["resolution_breach_count"] == 2
    assert report["resolved_late_count"] == 1
    first = report["breaches"][0]  # type: ignore[index]
    assert first["minutes_overdue"] == 300  # urgent, due 13:00, judged 18:00


def test_stats_report(sconn: sqlite3.Connection) -> None:
    first = open_ticket(sconn)
    servicedesk.add_message(
        sconn,
        str(first["number"]),
        body="On it",
        author="sam",
        entry_at="2026-01-05T10:00:00Z",  # 60 minutes, within 120
    )
    servicedesk.resolve_ticket(
        sconn,
        str(first["number"]),
        resolved_at="2026-01-05T13:00:00Z",  # 240, within 480
    )
    servicedesk.record_csat(sconn, str(first["number"]), score=5)
    second = open_ticket(sconn, subject="Slow one", priority="urgent")
    servicedesk.add_message(
        sconn,
        str(second["number"]),
        body="Sorry",
        author="sam",
        entry_at="2026-01-05T10:30:00Z",  # 90 minutes, past urgent 30
    )
    servicedesk.resolve_ticket(
        sconn,
        str(second["number"]),
        resolved_at="2026-01-05T15:00:00Z",  # 360, past 240
    )
    servicedesk.record_csat(sconn, str(second["number"]), score=4)
    servicedesk.reopen_ticket(sconn, str(second["number"]))
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["ticket_count"] == 2
    assert stats["avg_first_response_minutes"] == 75
    assert stats["first_response_within_sla_bp"] == 5000
    assert stats["avg_resolution_minutes"] == 240  # reopened ticket no longer counts
    assert stats["resolution_within_sla_bp"] == 10000
    assert stats["reopened_count"] == 1
    assert stats["reopen_rate_bp"] == 5000
    assert stats["csat_avg_hundredths"] == 450
    assert stats["by_priority"]["high"] == 1  # type: ignore[index]
    empty = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-02-01", period_end="2026-02-28"
    )
    assert empty["ticket_count"] == 0
    assert empty["avg_first_response_minutes"] is None
    assert empty["csat_avg_hundredths"] is None
