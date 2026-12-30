"""Service tests for scheduled report subscriptions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timezone

import pytest

from frostline import report_subscriptions as subs
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.report_subscriptions_schema import apply_report_subscriptions_schema

UTC = timezone.utc

# 2026-12-26 is a Saturday; 2026-12-28 the following Monday.
SATURDAY = "2026-12-26T05:00:00Z"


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


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("report_subscription_runs", "report_subscriptions"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="report subscription tables are missing"):
        subscribe(conn)
    apply_report_subscriptions_schema(conn)
    apply_report_subscriptions_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE report_subscription_runs")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_report_subscriptions_schema(conn)


def test_daily_first_due_and_period(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    assert created["status"] == "active"
    assert created["next_due_at"] == "2026-12-26T06:00:00Z"
    assert created["last_run_at"] == ""
    assert created["recipients"] == ["ops@example.com"]
    due = subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z")
    assert len(due) == 1
    assert due[0]["period_start"] == "2026-12-25"
    assert due[0]["period_end"] == "2026-12-25"
    assert due[0]["overdue"] is False
    # Created exactly at the send time, the first run is tomorrow.
    later = subscribe(sconn, name="evening", at="2026-12-26T06:00:00Z")
    assert later["next_due_at"] == "2026-12-27T06:00:00Z"


def test_weekly_and_monthly_first_due(sconn: sqlite3.Connection) -> None:
    weekly = subscribe(
        sconn,
        name="weekly compliance",
        report_kind="compliance",
        cadence="weekly",
        weekday=0,
        format="csv",
    )
    assert weekly["next_due_at"] == "2026-12-28T06:00:00Z"  # Monday
    due = subs.due_subscriptions(sconn, at="2026-12-28T06:00:00Z")
    assert due[0]["period_start"] == "2026-12-21"
    assert due[0]["period_end"] == "2026-12-27"

    monthly = subscribe(
        sconn,
        name="month-end valuation",
        report_kind="valuation",
        cadence="monthly",
        day_of_month=1,
    )
    assert monthly["next_due_at"] == "2027-01-01T06:00:00Z"
    due = subs.due_subscriptions(sconn, at="2027-01-01T07:00:00Z")
    by_name = {entry["name"]: entry for entry in due}
    assert by_name["month-end valuation"]["period_start"] == "2026-12-01"
    assert by_name["month-end valuation"]["period_end"] == "2026-12-31"
    assert by_name["month-end valuation"]["overdue"] is True


def test_monthly_day_31_clamps_to_month_end(sconn: sqlite3.Connection) -> None:
    created = subscribe(
        sconn,
        name="month end",
        cadence="monthly",
        day_of_month=31,
        at="2027-01-30T05:00:00Z",
    )
    assert created["next_due_at"] == "2027-01-31T06:00:00Z"
    run = subs.mark_run(sconn, int(created["id"]), at="2027-01-31T06:00:00Z", actor="ops")
    assert run["period_start"] == "2026-12-31"
    assert run["period_end"] == "2027-01-30"
    assert run["next_due_at"] == "2027-02-28T06:00:00Z"  # clamped, not March
    run = subs.mark_run(sconn, int(created["id"]), at="2027-02-28T06:00:00Z")
    assert run["period_start"] == "2027-01-31"  # tiles with the previous period
    assert run["period_end"] == "2027-02-27"
    assert run["next_due_at"] == "2027-03-31T06:00:00Z"


def test_start_on_stages_first_due(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, start_on="2026-12-30")
    assert created["next_due_at"] == "2026-12-30T06:00:00Z"
    assert subs.due_subscriptions(sconn, at="2026-12-29T06:00:00Z") == []


def test_create_validation(sconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="report_kind"):
        subscribe(sconn, report_kind="sales")
    with pytest.raises(ValidationError, match="cadence"):
        subscribe(sconn, cadence="hourly")
    with pytest.raises(ValidationError, match="format"):
        subscribe(sconn, format="pdf")
    with pytest.raises(ValidationError, match="weekday"):
        subscribe(sconn, cadence="weekly")
    with pytest.raises(ValidationError, match="neither"):
        subscribe(sconn, weekday=1)
    with pytest.raises(ValidationError, match="day_of_month"):
        subscribe(sconn, cadence="monthly", day_of_month=32)
    with pytest.raises(ValidationError, match="day_of_month"):
        subscribe(sconn, cadence="monthly", day_of_month=True)
    with pytest.raises(ValidationError, match="send_time"):
        subscribe(sconn, send_time="6:00")
    with pytest.raises(ValidationError, match="send_time"):
        subscribe(sconn, send_time="24:00")
    with pytest.raises(ValidationError, match="send_time"):
        subscribe(sconn, send_time="\u0660\u0666:\u0660\u0660")
    with pytest.raises(ValidationError, match="recipients"):
        subscribe(sconn, recipients="ops@example.com")
    with pytest.raises(ValidationError, match="at least one recipient"):
        subscribe(sconn, recipients=())
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=("not-an-email",))
    with pytest.raises(ValidationError, match="at"):
        subscribe(sconn, at="")
    with pytest.raises(ValidationError, match="at"):
        subscribe(sconn, at="2026-12-26T05:00:00")  # naive: no timezone


def test_recipients_deduped_and_name_unique(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, recipients=("Ops@Example.com", "ops@example.com", "qa@example.com"))
    assert created["recipients"] == ["ops@example.com", "qa@example.com"]
    with pytest.raises(ConflictError, match="already exists"):
        subscribe(sconn, name="Morning Occupancy")


def test_mark_run_advances_and_ledgers(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, format="csv")
    sub_id = int(created["id"])
    with pytest.raises(StateError, match="not due until"):
        subs.mark_run(sconn, sub_id, at="2026-12-26T05:59:00Z")
    run = subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z", note="sent", actor="ops")
    assert run["period_start"] == "2026-12-25"
    assert run["period_end"] == "2026-12-25"
    assert run["format"] == "csv"
    assert run["recipients"] == ["ops@example.com"]
    assert run["ran_by"] == "ops"
    assert run["next_due_at"] == "2026-12-27T06:00:00Z"
    shown = subs.get_subscription(sconn, sub_id)
    assert shown["last_run_at"] == "2026-12-26T06:00:00Z"
    # The same period cannot be marked twice.
    with pytest.raises(StateError, match="not due until"):
        subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")
    runs = subs.list_runs(sconn, subscription_id=sub_id)
    assert [entry["id"] for entry in runs] == [run["id"]]
    assert runs[0]["subscription_name"] == "morning occupancy"


def test_late_mark_covers_missed_periods_once(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")
    # Three daily periods pass unmarked; one late run settles them.
    due = subs.due_subscriptions(sconn, at="2026-12-30T05:00:00Z")
    assert due[0]["period_start"] == "2026-12-26"
    assert due[0]["period_end"] == "2026-12-26"
    run = subs.mark_run(sconn, sub_id, at="2026-12-30T05:00:00Z")
    assert run["period_start"] == "2026-12-26"
    assert run["period_end"] == "2026-12-26"
    assert run["next_due_at"] == "2026-12-30T06:00:00Z"
    run = subs.mark_run(sconn, sub_id, at="2026-12-30T06:00:00Z")
    assert run["period_start"] == "2026-12-27"  # stretched over the gap
    assert run["period_end"] == "2026-12-29"
    assert run["next_due_at"] == "2026-12-31T06:00:00Z"


def test_pause_resume_skips_missed_periods(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    paused = subs.pause_subscription(sconn, sub_id, at="2026-12-26T05:30:00Z")
    assert paused["status"] == "paused"
    assert subs.pause_subscription(sconn, sub_id)["status"] == "paused"  # idempotent
    assert subs.due_subscriptions(sconn, at="2026-12-30T06:00:00Z") == []
    with pytest.raises(StateError, match="paused"):
        subs.mark_run(sconn, sub_id, at="2026-12-30T06:00:00Z")
    resumed = subs.resume_subscription(sconn, sub_id, at="2026-12-30T05:00:00Z")
    assert resumed["status"] == "active"
    assert resumed["next_due_at"] == "2026-12-30T06:00:00Z"  # no backlog
    assert subs.resume_subscription(sconn, sub_id)["next_due_at"] == "2026-12-30T06:00:00Z"


def test_resume_never_reschedules_covered_period(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z")  # covers Dec 25
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T07:00:00Z")
    # Resuming before the next send time must not re-due Dec 25.
    resumed = subs.resume_subscription(sconn, sub_id, at="2026-12-27T05:00:00Z")
    assert resumed["next_due_at"] == "2026-12-27T06:00:00Z"
    run = subs.mark_run(sconn, sub_id, at="2026-12-27T06:00:00Z")
    assert run["period_start"] == "2026-12-26"
    assert run["period_end"] == "2026-12-26"


def test_list_filters_and_lookup_errors(sconn: sqlite3.Connection) -> None:
    subscribe(sconn)
    subscribe(sconn, name="weekly", cadence="weekly", weekday=4, report_kind="throughput")
    assert [entry["name"] for entry in subs.list_subscriptions(sconn)] == [
        "morning occupancy",
        "weekly",
    ]
    assert len(subs.list_subscriptions(sconn, cadence="weekly")) == 1
    assert len(subs.list_subscriptions(sconn, report_kind="occupancy")) == 1
    assert subs.list_subscriptions(sconn, status="paused") == []
    with pytest.raises(NotFoundError):
        subs.get_subscription(sconn, 999)
    with pytest.raises(ValidationError, match="whole number"):
        subs.get_subscription(sconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError):
        subs.list_runs(sconn, subscription_id=999)


def test_schedule_arithmetic_edges() -> None:
    monday = datetime(2026, 12, 28, 5, 0, tzinfo=UTC)
    assert subs.next_due_after("weekly", after=monday, weekday=0) == datetime(
        2026, 12, 28, 6, 0, tzinfo=UTC
    )
    assert subs.next_due_after(
        "weekly", after=datetime(2026, 12, 28, 6, 0, tzinfo=UTC), weekday=0
    ) == datetime(2027, 1, 4, 6, 0, tzinfo=UTC)
    # Leap-year February clamps the 31st to the 29th.
    assert subs.next_due_after(
        "monthly", after=datetime(2028, 2, 1, tzinfo=UTC), day_of_month=31
    ) == datetime(2028, 2, 29, 6, 0, tzinfo=UTC)
    assert subs.period_for_due("monthly", date(2027, 2, 1), day_of_month=1) == (
        date(2027, 1, 1),
        date(2027, 1, 31),
    )
    with pytest.raises(ValidationError, match="timezone-aware"):
        subs.next_due_after("daily", after=datetime(2026, 12, 26, 5, 0))
    with pytest.raises(ValidationError, match="past the calendar"):
        subs.next_due_after(
            "monthly", after=datetime(9999, 12, 31, 7, 0, tzinfo=UTC), day_of_month=31
        )


def test_mutations_are_audited(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z", actor="ops")
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T07:00:00Z", actor="ops")
    subs.resume_subscription(sconn, sub_id, at="2026-12-27T05:00:00Z", actor="ops")
    actions = [
        row[0]
        for row in sconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'report_subscription' ORDER BY id"
        )
    ]
    assert actions == [
        "report_subscription.created",
        "report_subscription.run_recorded",
        "report_subscription.paused",
        "report_subscription.resumed",
    ]
