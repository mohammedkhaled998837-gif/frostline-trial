"""Deep boundary tests for SLA deadlines, breaches, stats, and CSAT."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest

from frostline import servicedesk, servicedesk_reports
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.servicedesk_schema import apply_servicedesk_schema
from helpers import seed_customer

OPENED = "2026-01-05T09:00:00Z"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_servicedesk_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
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


def reply(conn: sqlite3.Connection, number: str, at: str) -> dict[str, object]:
    return servicedesk.add_message(conn, number, body="On it", author="sam", entry_at=at)


def test_breach_deadline_exact_moments(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)  # high: response 11:00, resolution 17:00
    number = str(ticket["number"])
    # Judged exactly at the response deadline: not yet breached.
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-05T11:00:00Z")
    assert report["breach_count"] == 0
    # One second past: response breach, but resolution is not overdue.
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-05T11:00:01Z")
    assert report["breach_count"] == 1
    assert report["response_breach_count"] == 1
    assert report["resolution_breach_count"] == 0
    assert report["breaches"][0]["minutes_overdue"] == 0  # type: ignore[index]
    reply(sconn, number, "2026-01-05T11:30:00Z")
    # Answered late, but the queue view only lists it once the
    # resolution deadline also passes.
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-05T17:00:00Z")
    assert report["breach_count"] == 0
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-05T17:01:00Z")
    assert report["breach_count"] == 1
    row = report["breaches"][0]  # type: ignore[index]
    assert row["response_breached"] is True
    assert row["resolution_breached"] is True
    assert row["minutes_overdue"] == 1


def test_resolved_exactly_at_deadline_is_not_late(sconn: sqlite3.Connection) -> None:
    on_time = open_ticket(sconn, subject="On time")
    servicedesk.resolve_ticket(sconn, str(on_time["number"]), resolved_at="2026-01-05T17:00:00Z")
    barely = open_ticket(sconn, subject="Thirty seconds late")
    servicedesk.resolve_ticket(sconn, str(barely["number"]), resolved_at="2026-01-05T17:00:30Z")
    late = open_ticket(sconn, subject="Ninety seconds late")
    servicedesk.resolve_ticket(sconn, str(late["number"]), resolved_at="2026-01-05T17:01:30Z")
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-06T09:00:00Z")
    assert report["breach_count"] == 0
    assert report["resolved_late_count"] == 2
    overdue = {
        row["number"]: row["minutes_overdue"]
        for row in report["resolved_late"]  # type: ignore[union-attr]
    }
    # Whole minutes floored: 30 seconds late is late, zero minutes over.
    assert overdue[barely["number"]] == 0
    assert overdue[late["number"]] == 1


def test_response_exactly_at_deadline_counts_within(sconn: sqlite3.Connection) -> None:
    exact = open_ticket(sconn, subject="Exact")
    reply(sconn, str(exact["number"]), "2026-01-05T11:00:00Z")
    second_late = open_ticket(sconn, subject="One second late")
    reply(sconn, str(second_late["number"]), "2026-01-05T11:00:01Z")
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    # Both average 120 whole minutes; only the exact one is within SLA.
    assert stats["avg_first_response_minutes"] == 120
    assert stats["first_response_within_sla_bp"] == 5000


def test_csat_bounds_and_closed_ticket(sconn: sqlite3.Connection) -> None:
    low = open_ticket(sconn, subject="Unhappy")
    servicedesk.resolve_ticket(sconn, str(low["number"]), resolved_at="2026-01-05T12:00:00Z")
    assert servicedesk.record_csat(sconn, str(low["number"]), score=1)["csat_score"] == 1
    high = open_ticket(sconn, subject="Delighted")
    servicedesk.resolve_ticket(sconn, str(high["number"]), resolved_at="2026-01-05T12:00:00Z")
    servicedesk.close_ticket(sconn, str(high["number"]))
    # CSAT may still land after closure.
    assert servicedesk.record_csat(sconn, str(high["number"]), score=5)["csat_score"] == 5
    third = open_ticket(sconn, subject="Bounds")
    servicedesk.resolve_ticket(sconn, str(third["number"]), resolved_at="2026-01-05T12:00:00Z")
    for bad in (0, 6, True):
        with pytest.raises(ValidationError):
            servicedesk.record_csat(sconn, str(third["number"]), score=bad)  # type: ignore[arg-type]
    # Reopening does not clear a recorded score, and it cannot be redone.
    servicedesk.reopen_ticket(sconn, str(high["number"]))
    record = servicedesk.get_ticket(sconn, str(high["number"]))
    assert record["csat_score"] == 5
    servicedesk.resolve_ticket(sconn, str(high["number"]), resolved_at="2026-01-05T14:00:00Z")
    with pytest.raises(ConflictError, match="already has"):
        servicedesk.record_csat(sconn, str(high["number"]), score=3)


def test_sla_policy_bounds(sconn: sqlite3.Connection) -> None:
    # Response and resolution targets may be equal.
    policy = servicedesk.set_sla_policy(
        sconn, "low", response_minutes=1440, resolution_minutes=1440
    )
    assert policy["response_minutes"] == 1440
    # One year is the longest promise allowed.
    servicedesk.set_sla_policy(sconn, "low", response_minutes=1, resolution_minutes=525600)
    with pytest.raises(ValidationError):
        servicedesk.set_sla_policy(sconn, "low", response_minutes=1, resolution_minutes=525601)
    with pytest.raises(ValidationError):
        servicedesk.set_sla_policy(
            sconn,
            "low",
            response_minutes=True,
            resolution_minutes=60,  # type: ignore[arg-type]
        )
    ticket = open_ticket(sconn, priority="low")
    assert ticket["response_due_at"] == "2026-01-05T09:01:00Z"
    assert ticket["resolution_due_at"] == "2027-01-05T09:00:00Z"


def test_stats_period_edges_and_cap(sconn: sqlite3.Connection) -> None:
    open_ticket(sconn, subject="Last second of January", opened_at="2026-01-31T23:59:59Z")
    open_ticket(sconn, subject="First second of February", opened_at="2026-02-01T00:00:00Z")
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["ticket_count"] == 1
    # 366 inclusive days is the longest stats period allowed.
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2027-01-01"
    )
    assert stats["ticket_count"] == 2
    with pytest.raises(ValidationError, match="longer than 366"):
        servicedesk_reports.servicedesk_stats(
            sconn, period_start="2026-01-01", period_end="2027-01-02"
        )


def test_stats_flooring(sconn: sqlite3.Connection) -> None:
    # Three tickets: one within response SLA, CSAT 5/4/4.
    specs = [
        ("2026-01-05T10:01:00Z", 5),  # 61 minutes, within high 120
        ("2026-01-05T12:02:00Z", 4),  # 182 minutes, late
        ("2026-01-05T12:02:00Z", 4),
    ]
    for index, (replied_at, score) in enumerate(specs):
        ticket = open_ticket(sconn, subject=f"Ticket {index}")
        reply(sconn, str(ticket["number"]), replied_at)
        servicedesk.resolve_ticket(sconn, str(ticket["number"]), resolved_at="2026-01-05T16:00:00Z")
        servicedesk.record_csat(sconn, str(ticket["number"]), score=score)
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["first_response_within_sla_bp"] == 3333
    assert stats["avg_first_response_minutes"] == (61 + 182 + 182) // 3
    assert stats["csat_avg_hundredths"] == 433
    assert stats["csat_count"] == 3


def test_priority_change_after_response_rejudges(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn, priority="normal")  # response due 17:00
    number = str(ticket["number"])
    reply(sconn, number, "2026-01-05T12:00:00Z")  # 180 minutes, within normal
    servicedesk.set_priority(sconn, number, priority="urgent")  # due was 09:30
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["avg_first_response_minutes"] == 180
    assert stats["first_response_within_sla_bp"] == 0
    servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T13:00:00Z")
    with pytest.raises(StateError, match="priority is settled"):
        servicedesk.set_priority(sconn, number, priority="low")


def test_transition_edges(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn)
    number = str(ticket["number"])
    # A message at the exact opening moment is allowed.
    reply(sconn, number, OPENED)
    assert servicedesk.get_ticket(sconn, number)["first_response_at"] == OPENED
    # Waiting straight from open, resolving from waiting.
    assert servicedesk.wait_ticket(sconn, number)["status"] == "waiting"
    with pytest.raises(StateError, match="cannot close"):
        servicedesk.close_ticket(sconn, number)
    resolved = servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T10:00:00Z")
    assert resolved["status"] == "resolved"
    with pytest.raises(StateError, match="cannot start work on"):
        servicedesk.start_ticket(sconn, number)
    # Resolving at the opening moment is a zero-minute resolution.
    instant = open_ticket(sconn, subject="Instant")
    servicedesk.resolve_ticket(sconn, str(instant["number"]), resolved_at=OPENED)
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["resolved_count"] == 2
    assert stats["avg_resolution_minutes"] == 30  # (60 + 0) // 2


def test_agent_reply_does_not_reopen_resolved(sconn: sqlite3.Connection) -> None:
    ticket = open_ticket(sconn, assignee="sam")
    number = str(ticket["number"])
    servicedesk.resolve_ticket(sconn, number, resolved_at="2026-01-05T12:00:00Z")
    record = servicedesk.add_message(
        sconn,
        number,
        body="Fix confirmed on our side",
        author="sam",
        entry_at="2026-01-05T12:30:00Z",
    )
    assert record["status"] == "resolved"
    assert record["reopened_count"] == 0
    # A customer internal note is refused even on a resolved ticket,
    # and does not reopen it as a side effect.
    with pytest.raises(ValidationError, match="internal"):
        servicedesk.add_message(
            sconn,
            number,
            body="secret",
            kind="internal",
            author_role="customer",
            entry_at="2026-01-05T12:45:00Z",
        )
    assert servicedesk.get_ticket(sconn, number)["status"] == "resolved"


def test_breach_ordering_and_waiting_counts(sconn: sqlite3.Connection) -> None:
    urgent = open_ticket(sconn, subject="Urgent", priority="urgent")  # due 13:00
    high = open_ticket(sconn, subject="High", priority="high")  # due 17:00
    waiting = open_ticket(sconn, subject="Waiting", priority="normal")  # due Jan 6 09:00
    servicedesk.wait_ticket(sconn, str(waiting["number"]))
    report = servicedesk_reports.sla_breach_report(sconn, as_of="2026-01-06T10:00:00Z")
    # Most overdue first; waiting tickets are still owed work.
    assert [row["number"] for row in report["breaches"]] == [  # type: ignore[union-attr]
        urgent["number"],
        high["number"],
        waiting["number"],
    ]
    overdue = [row["minutes_overdue"] for row in report["breaches"]]  # type: ignore[union-attr]
    assert overdue == sorted(overdue, reverse=True)
    assert report["response_breach_count"] == 3
    assert report["resolution_breach_count"] == 3


def test_seeded_stats_model(sconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    policies = {row["priority"]: row for row in servicedesk.list_sla_policies(sconn)}
    opened = datetime(2026, 1, 5, 9, 0)
    responded = response_within = response_total = 0
    resolved = resolution_within = resolution_total = 0
    csat_total = csat_count = 0
    for index in range(15):
        priority = rng.choice(["low", "normal", "high", "urgent"])
        ticket = open_ticket(sconn, subject=f"Seeded {index}", priority=priority)
        number = str(ticket["number"])
        policy = policies[priority]
        if rng.random() < 0.8:
            minutes = rng.randrange(0, 3000)
            reply(
                sconn, number, (opened + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
            )
            responded += 1
            response_total += minutes
            if minutes <= int(policy["response_minutes"]):
                response_within += 1
        if rng.random() < 0.7:
            minutes = rng.randrange(0, 6000)
            servicedesk.resolve_ticket(
                sconn,
                number,
                resolved_at=(opened + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            resolved += 1
            resolution_total += minutes
            if minutes <= int(policy["resolution_minutes"]):
                resolution_within += 1
            if rng.random() < 0.5:
                score = rng.randrange(1, 6)
                servicedesk.record_csat(sconn, number, score=score)
                csat_total += score
                csat_count += 1
    stats = servicedesk_reports.servicedesk_stats(
        sconn, period_start="2026-01-01", period_end="2026-01-31"
    )
    assert stats["ticket_count"] == 15
    assert stats["responded_count"] == responded
    assert stats["avg_first_response_minutes"] == (
        response_total // responded if responded else None
    )
    assert stats["first_response_within_sla_bp"] == (
        response_within * 10000 // responded if responded else None
    )
    assert stats["resolved_count"] == resolved
    assert stats["avg_resolution_minutes"] == (resolution_total // resolved if resolved else None)
    assert stats["resolution_within_sla_bp"] == (
        resolution_within * 10000 // resolved if resolved else None
    )
    assert stats["csat_count"] == csat_count
    assert stats["csat_avg_hundredths"] == (csat_total * 100 // csat_count if csat_count else None)
    assert sum(stats["by_priority"].values()) == 15  # type: ignore[union-attr]
    assert sum(stats["by_status"].values()) == 15  # type: ignore[union-attr]
