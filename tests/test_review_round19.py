"""Adversarial review of report subscriptions (round 19).

Each defect test was written failing-first against the round-19
services; the race and tiling guards at the end pin behaviour that
was already sound. Angles: paused periods stretched back into the
next run, backdated pause/resume bypassing the skip, recipient and
name shapes that corrupt the comma-joined storage or evade
uniqueness, hostile ids and schedule inputs crashing raw, and
calendar edges at both ends of the representable range.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from frostline import db as db_module
from frostline import report_subscriptions as subs
from frostline.errors import (
    ConflictError,
    DatabaseError,
    FrostlineError,
    StateError,
    ValidationError,
)
from frostline.report_subscriptions_schema import apply_report_subscriptions_schema

UTC = timezone.utc

# 2026-12-26 is a Saturday; 2026-12-28 the following Monday.
SATURDAY = "2026-12-26T05:00:00Z"
HOSTILE_TIMES: list[object] = ["", "   ", 0, False, []]


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_report_subscriptions_schema(conn)
    yield conn


def subscribe(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "name": "morning occupancy",
        "report_kind": "occupancy",
        "cadence": "daily",
        "recipients": ("ops@example.com",),
        "at": SATURDAY,
        "actor": "ops",
    }
    defaults.update(kwargs)
    return subs.create_subscription(conn, **defaults)  # type: ignore[arg-type]


# -- paused periods must stay skipped ------------------------------------


def test_paused_periods_not_stretched_into_next_run(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")  # covers Dec 25
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T07:00:00Z")
    resumed = subs.resume_subscription(sconn, sub_id, at="2026-12-30T05:00:00Z")
    assert resumed["next_due_at"] == "2026-12-30T06:00:00Z"
    # Dec 26-28 passed while paused: skipped, not caught up. The due
    # list must say so before the operator produces the report.
    due = subs.due_subscriptions(sconn, at="2026-12-30T06:00:00Z")
    assert due[0]["period_start"] == "2026-12-29"
    assert due[0]["period_end"] == "2026-12-29"
    run = subs.mark_run(sconn, sub_id, at="2026-12-30T06:00:00Z")
    assert run["period_start"] == "2026-12-29"
    assert run["period_end"] == "2026-12-29"
    # From there the ledger tiles again, including a late mark.
    run = subs.mark_run(sconn, sub_id, at="2027-01-02T06:00:00Z")
    assert run["period_start"] == "2026-12-30"
    assert run["period_end"] == "2026-12-30"
    run = subs.mark_run(sconn, sub_id, at="2027-01-03T06:00:00Z")
    assert run["period_start"] == "2026-12-31"
    assert run["period_end"] == "2027-01-02"


def test_monthly_paused_gap_not_stretched(sconn: sqlite3.Connection) -> None:
    created = subscribe(
        sconn,
        name="month end",
        cadence="monthly",
        day_of_month=31,
        at="2027-01-30T05:00:00Z",
    )
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2027-01-31T06:00:00Z")
    run = subs.mark_run(sconn, sub_id, at="2027-02-28T06:00:00Z")
    assert run["period_end"] == "2027-02-27"
    subs.pause_subscription(sconn, sub_id, at="2027-03-01T06:00:00Z")
    resumed = subs.resume_subscription(sconn, sub_id, at="2027-04-01T06:00:00Z")
    assert resumed["next_due_at"] == "2027-04-30T06:00:00Z"
    run = subs.mark_run(sconn, sub_id, at="2027-04-30T06:00:00Z")
    # March passed while paused; the April run covers April only.
    assert run["period_start"] == "2027-03-31"
    assert run["period_end"] == "2027-04-29"


# -- pause/resume chronology ----------------------------------------------


def test_resume_backdated_before_pause_refused(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")
    subs.pause_subscription(sconn, sub_id, at="2026-12-30T06:00:00Z")
    # Resuming "before" the pause would re-due the subscription in
    # the past and stretch the paused gap into the next run.
    with pytest.raises(ValidationError, match="before"):
        subs.resume_subscription(sconn, sub_id, at="2026-12-27T05:00:00Z")
    shown = subs.get_subscription(sconn, sub_id)
    assert shown["status"] == "paused"
    assert shown["next_due_at"] == "2026-12-27T06:00:00Z"


def test_pause_and_resume_before_creation_refused(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, cadence="weekly", weekday=0)
    sub_id = int(created["id"])
    with pytest.raises(ValidationError, match="before"):
        subs.pause_subscription(sconn, sub_id, at="2026-12-20T06:00:00Z")
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T05:30:00Z")
    # A resume stamped before creation would schedule a run (and a
    # covered period) from before the subscription existed.
    with pytest.raises(ValidationError, match="before"):
        subs.resume_subscription(sconn, sub_id, at="2026-12-20T12:00:00Z")
    shown = subs.get_subscription(sconn, sub_id)
    assert shown["status"] == "paused"
    assert shown["next_due_at"] == "2026-12-28T06:00:00Z"


# -- recipient and name shapes --------------------------------------------


def test_recipient_comma_control_and_overlong_refused(sconn: sqlite3.Connection) -> None:
    # Recipients are stored comma-joined; a comma inside one address
    # would split into two recipients nobody named.
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=("a,b@example.com",))
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=("ops\x01@example.com",))
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=("ops\x7f@example.com",))
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=(f"{'a' * 243}@example.com",))
    assert subs.list_subscriptions(sconn) == []
    # A 254-character address is the longest legitimate one.
    longest = f"{'a' * 242}@example.com"
    created = subscribe(sconn, recipients=(longest,))
    assert created["recipients"] == [longest]


def test_name_whitespace_collapsed_and_control_refused(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, name="morning  occupancy")
    assert created["name"] == "morning occupancy"
    # Spacing variants are the same subscription, not a second one.
    with pytest.raises(ConflictError, match="already exists"):
        subscribe(sconn, name="morning occupancy")
    with pytest.raises(ConflictError, match="already exists"):
        subscribe(sconn, name="morning\noccupancy")
    with pytest.raises(ValidationError, match="name"):
        subscribe(sconn, name="evening\x01report")


# -- hostile ids and schedule inputs ---------------------------------------


def test_huge_subscription_id_is_typed(sconn: sqlite3.Connection) -> None:
    subscribe(sconn)
    for hostile in (10**30, -(10**30)):
        with pytest.raises(ValidationError, match="whole number"):
            subs.get_subscription(sconn, hostile)
        with pytest.raises(ValidationError, match="whole number"):
            subs.pause_subscription(sconn, hostile)
        with pytest.raises(ValidationError, match="whole number"):
            subs.mark_run(sconn, hostile)
        with pytest.raises(ValidationError, match="whole number"):
            subs.list_runs(sconn, subscription_id=hostile)


def test_next_due_after_hostile_after_type() -> None:
    for hostile in ("2026-12-26T05:00:00Z", date(2026, 12, 26), None, 0, False):
        with pytest.raises(ValidationError, match="timezone-aware"):
            subs.next_due_after("daily", after=hostile)  # type: ignore[arg-type]


def test_period_for_due_hostile_inputs() -> None:
    with pytest.raises(ValidationError, match="date"):
        subs.period_for_due("daily", datetime(2026, 12, 26, tzinfo=UTC))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="date"):
        subs.period_for_due("daily", "2026-12-26")  # type: ignore[arg-type]
    for hostile in (True, 0, 32, "1", 1.0):
        with pytest.raises(ValidationError, match="day_of_month"):
            subs.period_for_due(
                "monthly",
                date(2027, 2, 1),
                day_of_month=hostile,  # type: ignore[arg-type]
            )
    # The cadence parameters are judged as a set, like creation.
    with pytest.raises(ValidationError, match="day_of_month"):
        subs.period_for_due("daily", date(2026, 12, 26), day_of_month=1)
    with pytest.raises(ValidationError, match="day_of_month"):
        subs.period_for_due("weekly", date(2026, 12, 28), day_of_month=1)


def test_hostile_falsy_moments_and_send_times(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            subs.pause_subscription(sconn, sub_id, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            subs.resume_subscription(sconn, sub_id, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            subs.mark_run(sconn, sub_id, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            subs.due_subscriptions(sconn, at=hostile)  # type: ignore[arg-type]
    for hostile in (600, None, b"06:00", "06:00:00", "06 :00"):
        with pytest.raises(ValidationError, match="send_time"):
            subscribe(sconn, name=f"bad {hostile!r}", send_time=hostile)  # type: ignore[arg-type]


# -- calendar edges ---------------------------------------------------------


def test_start_on_calendar_minimum(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, start_on="0001-01-01")
    assert created["next_due_at"] == "2026-12-26T06:00:00Z"


def test_last_period_end_calendar_max_and_corrupt(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    sconn.execute(
        "INSERT INTO report_subscription_runs (subscription_id, period_start, "
        "period_end, format, recipients, ran_at) VALUES (?, ?, ?, 'json', ?, ?)",
        (sub_id, "9999-12-31", "9999-12-31", "ops@example.com", "9999-12-31T06:00:00Z"),
    )
    sconn.commit()
    # The due list and a mark attempt judge the covered ledger
    # instead of overflowing past the calendar.
    due = subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z")
    assert len(due) == 1
    with pytest.raises(StateError, match="already has runs covering"):
        subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T07:00:00Z")
    with pytest.raises(ValidationError, match="past the calendar"):
        subs.resume_subscription(sconn, sub_id, at="2026-12-27T05:00:00Z")

    other = subscribe(sconn, name="corrupt ledger")
    other_id = int(other["id"])
    sconn.execute(
        "INSERT INTO report_subscription_runs (subscription_id, period_start, "
        "period_end, format, recipients, ran_at) VALUES (?, ?, ?, 'json', ?, ?)",
        (other_id, "2026-12-20", "not-a-date", "ops@example.com", "2026-12-26T06:00:00Z"),
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="period_end"):
        subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z")


# -- guards: tiling and races (already sound) -------------------------------


def test_monthly_day_31_tiles_across_leap_february(sconn: sqlite3.Connection) -> None:
    created = subscribe(
        sconn,
        name="month end",
        cadence="monthly",
        day_of_month=31,
        at="2027-12-30T05:00:00Z",
    )
    sub_id = int(created["id"])
    periods = []
    for due_at in (
        "2027-12-31T06:00:00Z",
        "2028-01-31T06:00:00Z",
        "2028-02-29T06:00:00Z",  # leap year clamp
        "2028-03-31T06:00:00Z",
        "2028-04-30T06:00:00Z",
    ):
        run = subs.mark_run(sconn, sub_id, at=due_at)
        periods.append((run["period_start"], run["period_end"]))
    for index in range(1, len(periods)):
        prev_end = date.fromisoformat(str(periods[index - 1][1]))
        assert date.fromisoformat(str(periods[index][0])) == prev_end + timedelta(days=1)


def _race(path: str, fn: Any) -> list[str]:
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        conn = db_module.connect(path)
        try:
            barrier.wait(timeout=10)
            fn(conn)
            results.append("ok")
        except FrostlineError as exc:
            results.append(type(exc).__name__)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return sorted(results)


def test_double_mark_run_and_create_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "subscriptions.db")
    conn = db_module.connect(path)
    try:
        apply_report_subscriptions_schema(conn)
        created = subscribe(conn)
        sub_id = int(created["id"])
    finally:
        conn.close()
    assert _race(path, lambda c: subs.mark_run(c, sub_id, at="2026-12-26T06:00:00Z")) == [
        "StateError",
        "ok",
    ]
    assert _race(path, lambda c: subscribe(c, name="raced")) == ["ConflictError", "ok"]
    conn = db_module.connect(path)
    try:
        assert len(subs.list_runs(conn, subscription_id=sub_id)) == 1
        assert len(subs.list_subscriptions(conn)) == 2
    finally:
        conn.close()


def test_double_pause_resume_race_one_audit_entry(tmp_path: Path) -> None:
    path = str(tmp_path / "subscriptions.db")
    conn = db_module.connect(path)
    try:
        apply_report_subscriptions_schema(conn)
        created = subscribe(conn)
        sub_id = int(created["id"])
    finally:
        conn.close()
    assert _race(path, lambda c: subs.pause_subscription(c, sub_id, at="2026-12-26T07:00:00Z")) == [
        "ok",
        "ok",
    ]
    assert _race(
        path, lambda c: subs.resume_subscription(c, sub_id, at="2026-12-27T05:00:00Z")
    ) == ["ok", "ok"]
    conn = db_module.connect(path)
    try:
        actions = [
            row[0]
            for row in conn.execute(
                "SELECT action FROM audit_log WHERE entity = 'report_subscription' "
                "AND action IN ('report_subscription.paused', 'report_subscription.resumed') "
                "ORDER BY id"
            )
        ]
        assert actions == ["report_subscription.paused", "report_subscription.resumed"]
        assert subs.get_subscription(conn, sub_id)["next_due_at"] == "2026-12-27T06:00:00Z"
    finally:
        conn.close()
