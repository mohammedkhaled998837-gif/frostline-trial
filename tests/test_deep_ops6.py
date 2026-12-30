"""Deep boundary tests for incident closure gates and overdue edges."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from frostline import incidents, incidents_reports, sites
from frostline.errors import StateError, ValidationError
from frostline.incidents_schema import apply_incidents_schema
from frostline.timeutil import today_utc
from helpers import seed_chamber

TODAY = today_utc()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


@pytest.fixture()
def iconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_incidents_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    seed_chamber(conn, "FZ-01")
    yield conn


def report(conn: sqlite3.Connection, **kwargs: object) -> str:
    defaults: dict[str, object] = {
        "category": "temperature",
        "title": "Freezer warmed",
        "severity": "high",
        "chamber_code": "FZ-01",
    }
    defaults.update(kwargs)
    return str(incidents.create_incident(conn, **defaults)["number"])  # type: ignore[arg-type]


def add(conn: sqlite3.Connection, number: str, **kwargs: object) -> int:
    defaults: dict[str, object] = {
        "kind": "corrective",
        "description": "Fix it",
        "owner": "ops",
        "due_date": day(3),
    }
    defaults.update(kwargs)
    return int(incidents.add_action(conn, number, **defaults)["id"])  # type: ignore[arg-type]


def settled(conn: sqlite3.Connection, number: str) -> None:
    incidents.record_root_cause(conn, number, root_cause="Seal torn")
    incidents.complete_action(conn, add(conn, number))
    incidents.mark_awaiting_verification(conn, number)


def test_in_progress_action_blocks_verification_like_open(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    incidents.record_root_cause(iconn, number, root_cause="Seal torn")
    incidents.complete_action(iconn, add(iconn, number))
    started = add(iconn, number, description="Second fix")
    incidents.start_action(iconn, started)
    with pytest.raises(StateError, match="1 open action"):
        incidents.mark_awaiting_verification(iconn, number)
    incidents.complete_action(iconn, started)
    assert incidents.mark_awaiting_verification(iconn, number)["status"] == (
        "awaiting_verification"
    )


def test_cancelled_actions_neither_block_nor_satisfy(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    incidents.record_root_cause(iconn, number, root_cause="Seal torn")
    incidents.complete_action(iconn, add(iconn, number))
    incidents.cancel_action(iconn, add(iconn, number, description="Dupe"), reason="duplicate")
    assert incidents.mark_awaiting_verification(iconn, number)["status"] == (
        "awaiting_verification"
    )


def test_verification_gate_from_open_without_investigation(iconn: sqlite3.Connection) -> None:
    # Investigation is not a prerequisite: a settled open incident verifies.
    number = report(iconn)
    settled(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    assert incidents.close_incident(iconn, number)["status"] == "closed"


def test_second_pass_then_fail_reopens_and_blocks_close(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    settled(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    incidents.record_effectiveness(iconn, number, result="pass", note="rechecked")
    failed = incidents.record_effectiveness(iconn, number, result="fail")
    assert failed["status"] == "investigating"
    assert failed["effectiveness_result"] == "fail"
    with pytest.raises(StateError, match="only an incident awaiting"):
        incidents.close_incident(iconn, number)
    # The completed action still counts; re-settling needs no new action.
    incidents.mark_awaiting_verification(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    assert incidents.close_incident(iconn, number)["status"] == "closed"


def test_close_is_terminal_and_idempotent_refusal(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    settled(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    incidents.close_incident(iconn, number)
    with pytest.raises(StateError, match="only an incident awaiting"):
        incidents.close_incident(iconn, number)
    with pytest.raises(StateError, match="cannot be cancelled"):
        incidents.cancel_incident(iconn, number, reason="too late")
    with pytest.raises(StateError, match="effectiveness"):
        incidents.record_effectiveness(iconn, number, result="pass")
    with pytest.raises(StateError, match="cannot await verification"):
        incidents.mark_awaiting_verification(iconn, number)


def test_effectiveness_checked_before_incident_is_refused(iconn: sqlite3.Connection) -> None:
    occurred = f"{day(-2)}T10:00:00Z"
    number = report(iconn, occurred_at=occurred, reported_at=f"{day(-2)}T11:00:00Z")
    incidents.record_root_cause(iconn, number, root_cause="Seal torn")
    incidents.complete_action(iconn, add(iconn, number), completed_at=occurred)
    incidents.mark_awaiting_verification(iconn, number)
    with pytest.raises(ValidationError, match="precede"):
        incidents.record_effectiveness(
            iconn, number, result="pass", checked_at=f"{day(-2)}T09:59:59Z"
        )
    # Exactly at occurrence is the boundary and is accepted.
    checked = incidents.record_effectiveness(iconn, number, result="pass", checked_at=occurred)
    assert checked["effectiveness_result"] == "pass"


def test_timeline_entry_at_occurrence_accepted_before_refused(
    iconn: sqlite3.Connection,
) -> None:
    occurred = f"{day(-1)}T10:00:00Z"
    number = report(iconn, occurred_at=occurred, reported_at=f"{day(-1)}T10:00:00Z")
    noted = incidents.add_timeline_entry(iconn, number, body="At the moment", entry_at=occurred)
    assert noted["timeline"][-1]["body"] == "At the moment"  # type: ignore[index]
    with pytest.raises(ValidationError, match="precede"):
        incidents.add_timeline_entry(
            iconn, number, body="Too early", entry_at=f"{day(-1)}T09:59:59Z"
        )


def test_overdue_due_yesterday_today_tomorrow(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    add(iconn, number, description="yesterday", due_date=day(-1))
    add(iconn, number, description="today", due_date=day(0))
    add(iconn, number, description="tomorrow", due_date=day(1))
    rows = incidents_reports.overdue_actions(iconn, as_of=day(0))
    assert rows["overdue_count"] == 1
    assert rows["actions"][0]["days_overdue"] == 1
    rows = incidents_reports.overdue_actions(iconn, as_of=day(1))
    assert rows["overdue_count"] == 2
    assert [row["days_overdue"] for row in rows["actions"]] == [2, 1]


def test_overdue_in_progress_counts_cancelled_and_completed_do_not(
    iconn: sqlite3.Connection,
) -> None:
    number = report(iconn)
    started = add(iconn, number, description="started", due_date=day(-4))
    incidents.start_action(iconn, started)
    cancelled = add(iconn, number, description="cancelled", due_date=day(-4))
    incidents.cancel_action(iconn, cancelled, reason="not needed")
    done = add(iconn, number, description="done", due_date=day(-4))
    incidents.complete_action(iconn, done)
    rows = incidents_reports.overdue_actions(iconn, as_of=day(0))
    assert rows["overdue_count"] == 1
    assert rows["actions"][0]["status"] == "in_progress"
    assert rows["actions"][0]["days_overdue"] == 4


def test_overdue_order_severity_then_age_then_id(iconn: sqlite3.Connection) -> None:
    low = report(iconn, severity="low", title="low")
    crit = report(iconn, severity="critical", title="crit")
    add(iconn, low, description="ancient low", due_date=day(-30))
    add(iconn, crit, description="crit newer", due_date=day(-1))
    add(iconn, crit, description="crit older", due_date=day(-5))
    add(iconn, crit, description="crit same age", due_date=day(-5))
    rows = incidents_reports.overdue_actions(iconn, as_of=day(0))["actions"]
    assert [row["description"] for row in rows] == [
        "crit older",
        "crit same age",
        "crit newer",
        "ancient low",
    ]


def test_overdue_owner_filter_trims_and_misses_cleanly(iconn: sqlite3.Connection) -> None:
    number = report(iconn)
    add(iconn, number, owner="ops", due_date=day(-2))
    assert incidents_reports.overdue_actions(iconn, owner=" ops ")["overdue_count"] == 1
    assert incidents_reports.overdue_actions(iconn, owner="nobody")["overdue_count"] == 0
    with pytest.raises(ValidationError):
        incidents_reports.overdue_actions(iconn, as_of="not-a-date")


def test_action_due_date_in_past_is_allowed_and_immediately_overdue(
    iconn: sqlite3.Connection,
) -> None:
    number = report(iconn)
    add(iconn, number, due_date=day(-365))
    rows = incidents_reports.overdue_actions(iconn, as_of=day(0))
    assert rows["actions"][0]["days_overdue"] == 365


def test_stats_period_edges_use_occurred_date(iconn: sqlite3.Connection) -> None:
    report(iconn, occurred_at=f"{day(-10)}T23:59:59Z", reported_at=f"{day(-9)}T00:00:00Z")
    report(iconn, occurred_at=f"{day(-5)}T00:00:00Z", reported_at=f"{day(-5)}T01:00:00Z")
    report(iconn, occurred_at=f"{day(0)}T00:00:00Z", reported_at=f"{day(0)}T01:00:00Z")
    stats = incidents_reports.incident_stats(iconn, period_start=day(-10), period_end=day(-5))
    assert stats["total"] == 2
    stats = incidents_reports.incident_stats(iconn, period_start=day(-9), period_end=day(-6))
    assert stats["total"] == 0
    stats = incidents_reports.incident_stats(iconn, period_start=day(0), period_end=day(0))
    assert stats["total"] == 1


def test_stats_avg_days_to_close_floors(iconn: sqlite3.Connection) -> None:
    # Two incidents closed today; occurred 3 and 4 days ago -> avg floor 3.
    for offset in (-3, -4):
        number = report(
            iconn,
            occurred_at=f"{day(offset)}T23:00:00Z",
            reported_at=f"{day(offset)}T23:30:00Z",
        )
        settled(iconn, number)
        incidents.record_effectiveness(iconn, number, result="pass")
        incidents.close_incident(iconn, number)
    stats = incidents_reports.incident_stats(iconn, period_start=day(-10), period_end=day(0))
    assert stats["closed_count"] == 2
    # Whole days from late-evening occurrence to now: 2 and 3, or 3 and 4
    # depending on the time of day the suite runs; the floor of the mean
    # is one of the two values, never rounded up past both.
    assert stats["avg_days_to_close"] in (2, 3)


def test_stats_open_action_count_scoped_to_period(iconn: sqlite3.Connection) -> None:
    inside = report(iconn, occurred_at=f"{day(-2)}T10:00:00Z", reported_at=f"{day(-2)}T11:00:00Z")
    outside = report(
        iconn, occurred_at=f"{day(-40)}T10:00:00Z", reported_at=f"{day(-40)}T11:00:00Z"
    )
    add(iconn, inside)
    add(iconn, inside, description="second")
    add(iconn, outside)
    stats = incidents_reports.incident_stats(iconn, period_start=day(-7), period_end=day(0))
    assert stats["open_action_count"] == 2
    assert stats["total"] == 1


def test_seeded_overdue_model_reconciles(iconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    severities = ["low", "medium", "high", "critical"]
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    expected: list[tuple[int, int, int]] = []
    for index in range(12):
        severity = rng.choice(severities)
        number = report(iconn, severity=severity, title=f"incident {index}")
        for _ in range(rng.randint(0, 3)):
            due_offset = rng.randint(-20, 5)
            action_id = add(iconn, number, due_date=day(due_offset))
            roll = rng.random()
            if roll < 0.25:
                incidents.complete_action(iconn, action_id)
            elif roll < 0.4:
                incidents.cancel_action(iconn, action_id, reason="seeded")
            elif due_offset < 0:
                expected.append((rank[severity], due_offset, action_id))
    rows = incidents_reports.overdue_actions(iconn, as_of=day(0))["actions"]
    expected.sort(key=lambda item: (item[0], item[1], item[2]))
    assert [int(row["id"]) for row in rows] == [item[2] for item in expected]
    assert all(
        int(row["days_overdue"]) == -item[1] for row, item in zip(rows, expected, strict=True)
    )
    assert isinstance(TODAY, date)
