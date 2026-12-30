"""Deep boundary tests for scheduled report subscriptions.

The service suite pins the happy paths; this file pins the edges
around them: strictly-after due moments at the second, month-end
clamping across leap and non-leap Februaries, period tiling over
long chains and seeded late marks, catch-up runs that settle many
missed periods in one ledger row, and the recipient list bounds.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone

import pytest

from frostline import report_subscriptions as subs
from frostline.errors import StateError, ValidationError
from frostline.report_subscriptions_schedule import clean_send_time
from frostline.report_subscriptions_schema import apply_report_subscriptions_schema
from frostline.timeutil import parse_ts

UTC = timezone.utc

# 2026-12-26 is a Saturday, 2026-12-28 the following Monday,
# 2027-01-01 a Friday, and 2028 is a leap year.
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


def at(  # noqa: PLR0917 - a datetime literal helper reads best positionally
    year: int, month: int, day: int, hour: int = 5, minute: int = 0, second: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


# --- daily next-due: strictly after, at the second -------------------


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (at(2026, 12, 26, 5, 59, 59), at(2026, 12, 26, 6)),  # one second early
        (at(2026, 12, 26, 6, 0, 0), at(2026, 12, 27, 6)),  # exactly due: tomorrow
        (at(2026, 12, 26, 6, 0, 1), at(2026, 12, 27, 6)),  # one second late
        (at(2026, 12, 31, 7), at(2027, 1, 1, 6)),  # year boundary
        (at(2028, 2, 28, 7), at(2028, 2, 29, 6)),  # leap February
        (at(2027, 2, 28, 7), at(2027, 3, 1, 6)),  # non-leap February
        (at(2026, 4, 30, 7), at(2026, 5, 1, 6)),  # 30-day month end
    ],
)
def test_daily_next_due_is_strictly_after(after: datetime, expected: datetime) -> None:
    assert subs.next_due_after("daily", after=after) == expected


@pytest.mark.parametrize(
    ("send_time", "after", "expected"),
    [
        ("00:00", at(2026, 12, 26, 0, 0, 0), at(2026, 12, 27, 0)),
        ("00:00", at(2026, 12, 25, 23, 59, 59), at(2026, 12, 26, 0)),
        ("23:59", at(2026, 12, 26, 23, 58), at(2026, 12, 26, 23, 59)),
        ("23:59", at(2026, 12, 26, 23, 59), at(2026, 12, 27, 23, 59)),
    ],
)
def test_daily_send_time_day_edges(send_time: str, after: datetime, expected: datetime) -> None:
    assert subs.next_due_after("daily", after=after, send_time=send_time) == expected


def test_next_due_judges_the_utc_moment_not_the_wall_clock() -> None:
    # 07:30 at +02:00 is 05:30 UTC, still before the 06:00 send.
    plus_two = timezone(timedelta(hours=2))
    after = datetime(2026, 12, 26, 7, 30, tzinfo=plus_two)
    assert subs.next_due_after("daily", after=after) == at(2026, 12, 26, 6)
    # 01:30 at -05:00 is 06:30 UTC, past the send: tomorrow.
    minus_five = timezone(timedelta(hours=-5))
    after = datetime(2026, 12, 26, 1, 30, tzinfo=minus_five)
    assert subs.next_due_after("daily", after=after) == at(2026, 12, 27, 6)


# --- weekly next-due ---------------------------------------------------


@pytest.mark.parametrize("weekday", range(7))
def test_weekly_lands_on_the_chosen_weekday(weekday: int) -> None:
    # From Monday 2026-12-28 05:00 every weekday falls in this week.
    due = subs.next_due_after("weekly", after=at(2026, 12, 28), weekday=weekday)
    assert due == at(2026, 12, 28, 6) + timedelta(days=weekday)
    assert due.weekday() == weekday


@pytest.mark.parametrize(
    ("after", "weekday", "expected"),
    [
        (at(2026, 12, 28, 6), 0, at(2027, 1, 4, 6)),  # exactly due Monday: +7
        (at(2026, 12, 29), 0, at(2027, 1, 4, 6)),  # day after: next week
        (at(2026, 12, 30), 0, at(2027, 1, 4, 6)),  # across the year boundary
        (at(2026, 12, 31), 4, at(2027, 1, 1, 6)),  # Friday is New Year's Day
        (at(2028, 2, 28), 1, at(2028, 2, 29, 6)),  # leap day is a Tuesday
        (at(2028, 2, 29, 7), 1, at(2028, 3, 7, 6)),  # past it: a week on
    ],
)
def test_weekly_wraps(after: datetime, weekday: int, expected: datetime) -> None:
    assert subs.next_due_after("weekly", after=after, weekday=weekday) == expected


# --- monthly next-due and clamping ------------------------------------


@pytest.mark.parametrize(
    ("day_of_month", "after", "expected"),
    [
        (31, at(2027, 2, 1), at(2027, 2, 28, 6)),  # non-leap clamp
        (31, at(2028, 2, 1), at(2028, 2, 29, 6)),  # leap clamp
        (30, at(2027, 2, 1), at(2027, 2, 28, 6)),
        (29, at(2027, 2, 1), at(2027, 2, 28, 6)),
        (29, at(2028, 2, 1), at(2028, 2, 29, 6)),  # no clamp needed
        (31, at(2026, 4, 1), at(2026, 4, 30, 6)),  # April has 30 days
        (31, at(2026, 1, 1), at(2026, 1, 31, 6)),  # January keeps the 31st
        (28, at(2027, 2, 1), at(2027, 2, 28, 6)),
        (1, at(2026, 12, 1, 6), at(2027, 1, 1, 6)),  # exactly due: next month
        (31, at(2026, 12, 31, 6), at(2027, 1, 31, 6)),  # year roll, no clamp
        (31, at(2027, 2, 28, 6), at(2027, 3, 31, 6)),  # clamped due passed
        (15, at(2026, 12, 15, 5, 59, 59), at(2026, 12, 15, 6)),
    ],
)
def test_monthly_clamping(day_of_month: int, after: datetime, expected: datetime) -> None:
    due = subs.next_due_after("monthly", after=after, day_of_month=day_of_month)
    assert due == expected


def test_monthly_chain_never_skips_a_month() -> None:
    # Walking due-to-due for the 31st visits every month exactly once,
    # clamping short months instead of skipping into the next.
    moment = at(2026, 1, 1)
    months = []
    for _ in range(24):
        moment = subs.next_due_after("monthly", after=moment, day_of_month=31)
        months.append((moment.year, moment.month))
    assert months == [(2026 + index // 12, index % 12 + 1) for index in range(24)]


# --- periods ------------------------------------------------------------


@pytest.mark.parametrize(
    ("cadence", "due_date", "day_of_month", "expected"),
    [
        ("daily", date(2028, 2, 29), None, (date(2028, 2, 28), date(2028, 2, 28))),
        ("daily", date(2027, 1, 1), None, (date(2026, 12, 31), date(2026, 12, 31))),
        ("weekly", date(2027, 1, 4), None, (date(2026, 12, 28), date(2027, 1, 3))),
        ("weekly", date(2028, 3, 1), None, (date(2028, 2, 23), date(2028, 2, 29))),
        ("monthly", date(2027, 2, 28), 31, (date(2027, 1, 31), date(2027, 2, 27))),
        ("monthly", date(2027, 3, 31), 31, (date(2027, 2, 28), date(2027, 3, 30))),
        ("monthly", date(2028, 2, 29), 31, (date(2028, 1, 31), date(2028, 2, 28))),
        ("monthly", date(2028, 3, 31), 31, (date(2028, 2, 29), date(2028, 3, 30))),
        ("monthly", date(2026, 4, 30), 31, (date(2026, 3, 31), date(2026, 4, 29))),
        ("monthly", date(2027, 1, 31), 31, (date(2026, 12, 31), date(2027, 1, 30))),
        ("monthly", date(2027, 2, 28), 29, (date(2027, 1, 29), date(2027, 2, 27))),
        ("monthly", date(2027, 3, 29), 29, (date(2027, 2, 28), date(2027, 3, 28))),
    ],
)
def test_period_for_due(
    cadence: str,
    due_date: date,
    day_of_month: int | None,
    expected: tuple[date, date],
) -> None:
    assert subs.period_for_due(cadence, due_date, day_of_month=day_of_month) == expected


def test_period_for_due_validation() -> None:
    with pytest.raises(ValidationError, match="day_of_month"):
        subs.period_for_due("monthly", date(2027, 2, 1))
    with pytest.raises(ValidationError, match="cadence"):
        subs.period_for_due("hourly", date(2027, 2, 1))
    with pytest.raises(ValidationError, match="past the calendar"):
        subs.period_for_due("daily", date(1, 1, 1))


@pytest.mark.parametrize("day_of_month", [1, 15, 28, 29, 30, 31])
def test_monthly_periods_tile_over_two_years(day_of_month: int) -> None:
    # Consecutive due periods share an edge: no gap, no overlap,
    # even where clamping shortens a month.
    moment = at(2026, 12, 1)
    previous_end: date | None = None
    for _ in range(24):
        moment = subs.next_due_after("monthly", after=moment, day_of_month=day_of_month)
        start, end = subs.period_for_due("monthly", moment.date(), day_of_month=day_of_month)
        assert start <= end
        if previous_end is not None:
            assert start == previous_end + timedelta(days=1)
        previous_end = end


@pytest.mark.parametrize("weekday", range(7))
def test_weekly_periods_tile(weekday: int) -> None:
    moment = at(2026, 12, 1)
    previous_end: date | None = None
    for _ in range(30):
        moment = subs.next_due_after("weekly", after=moment, weekday=weekday)
        start, end = subs.period_for_due("weekly", moment.date())
        assert (end - start).days == 6
        if previous_end is not None:
            assert start == previous_end + timedelta(days=1)
        previous_end = end


# --- send_time and schedule-parameter validation -----------------------


@pytest.mark.parametrize("value", ["00:00", "23:59", "06:00", " 06:00 "])
def test_send_time_accepted(value: str) -> None:
    assert clean_send_time(value).strftime("%H:%M") == value.strip()


@pytest.mark.parametrize(
    "value",
    [
        "24:00",
        "23:60",
        "6:00",
        "06:0",
        "0600",
        "06:00:00",
        "-01:00",
        "+06:00",
        "06 :00",
        "",
        "ab:cd",
        600,
        None,
        True,
    ],
)
def test_send_time_refused(value: object) -> None:
    with pytest.raises(ValidationError, match="send_time"):
        clean_send_time(value)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cadence": "weekly", "weekday": 7},
        {"cadence": "weekly", "weekday": -1},
        {"cadence": "weekly", "weekday": True},
        {"cadence": "weekly", "weekday": 1.0},
        {"cadence": "weekly", "weekday": 1, "day_of_month": 1},
        {"cadence": "monthly", "day_of_month": 0},
        {"cadence": "monthly", "day_of_month": 32},
        {"cadence": "monthly", "day_of_month": 15, "weekday": 1},
        {"cadence": "daily", "weekday": 1},
        {"cadence": "daily", "day_of_month": 1},
    ],
)
def test_schedule_parameters_judged_as_a_set(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        subs.next_due_after(after=at(2026, 12, 26), **kwargs)  # type: ignore[arg-type]


# --- recipients ----------------------------------------------------------


def test_recipient_count_bounds(sconn: sqlite3.Connection) -> None:
    twenty = tuple(f"user{index}@example.com" for index in range(20))
    created = subscribe(sconn, recipients=twenty)
    assert created["recipients"] == list(twenty)
    # A 21st distinct address is refused and creates nothing.
    with pytest.raises(ValidationError, match="at most 20"):
        subscribe(sconn, name="too many", recipients=(*twenty, "extra@example.com"))
    assert [entry["name"] for entry in subs.list_subscriptions(sconn)] == ["morning occupancy"]
    # But 21 entries that dedupe to 20 are fine: the bound is on
    # the cleaned list, not the raw input.
    with_dup = (*twenty, "USER0@example.com")
    assert len(subscribe(sconn, name="with dup", recipients=with_dup)["recipients"]) == 20  # type: ignore[arg-type]


def test_recipient_cleaning(sconn: sqlite3.Connection) -> None:
    created = subscribe(
        sconn,
        recipients=(
            "  Ops+Alerts@Sub.Example.COM ",
            "ops+alerts@sub.example.com",
            "qa_team@example.co.uk",
        ),
    )
    assert created["recipients"] == [
        "ops+alerts@sub.example.com",
        "qa_team@example.co.uk",
    ]


@pytest.mark.parametrize(
    "recipients",
    [
        ("",),
        ("a@b",),  # no dot in the domain
        ("a@@b.com",),
        ("a b@c.com",),
        ("@example.com",),
        ("a@.com",),
        ("a@example.",),
        (42,),
        (None,),
        ("ok@example.com", "broken"),
    ],
)
def test_recipient_refused(sconn: sqlite3.Connection, recipients: tuple[object, ...]) -> None:
    with pytest.raises(ValidationError, match="recipient"):
        subscribe(sconn, recipients=recipients)
    assert subs.list_subscriptions(sconn) == []


# --- creation boundaries -------------------------------------------------


def test_create_normalises_and_bounds(sconn: sqlite3.Connection) -> None:
    created = subscribe(
        sconn,
        name="  " + "x" * 120 + "  ",
        report_kind=" Occupancy ",
        cadence="DAILY",
        format="CSV",
    )
    assert created["name"] == "x" * 120
    assert created["report_kind"] == "occupancy"
    assert created["cadence"] == "daily"
    assert created["format"] == "csv"
    with pytest.raises(ValidationError, match="at most 120"):
        subscribe(sconn, name="y" * 121)
    with pytest.raises(ValidationError, match="must not be empty"):
        subscribe(sconn, name="   ")


def test_start_on_edges(sconn: sqlite3.Connection) -> None:
    # A midnight send staged for tomorrow is due at that midnight,
    # not pushed a day by the staging bound.
    created = subscribe(sconn, name="midnight", send_time="00:00", start_on="2026-12-27")
    assert created["next_due_at"] == "2026-12-27T00:00:00Z"
    # A start_on in the past is inert: creation time governs.
    past = subscribe(sconn, name="past start", start_on="2026-12-01")
    assert past["next_due_at"] == "2026-12-26T06:00:00Z"
    # Staging a weekly subscription lands on its weekday on/after start.
    weekly = subscribe(
        sconn, name="staged weekly", cadence="weekly", weekday=0, start_on="2026-12-29"
    )
    assert weekly["next_due_at"] == "2027-01-04T06:00:00Z"
    with pytest.raises(ValidationError, match="start_on"):
        subscribe(sconn, name="bad start", start_on="2026-02-30")


# --- due list ------------------------------------------------------------


def test_due_list_order_overdue_and_limit(sconn: sqlite3.Connection) -> None:
    subscribe(sconn, name="bravo", at="2026-12-25T05:00:00Z")  # due Dec 25
    subscribe(sconn, name="alpha", at="2026-12-25T05:00:00Z")  # due Dec 25
    subscribe(sconn, name="charlie")  # due Dec 26
    subscribe(sconn, name="future", start_on="2027-01-10")
    due = subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z")
    # Oldest due first, name breaks the tie, future excluded.
    assert [entry["name"] for entry in due] == ["alpha", "bravo", "charlie"]
    assert [entry["overdue"] for entry in due] == [True, True, False]
    # One second later charlie is overdue too.
    due = subs.due_subscriptions(sconn, at="2026-12-26T06:00:01Z")
    assert due[-1]["overdue"] is True
    limited = subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z", limit=2)
    assert [entry["name"] for entry in limited] == ["alpha", "bravo"]
    with pytest.raises(ValidationError, match="limit"):
        subs.due_subscriptions(sconn, at="2026-12-26T06:00:00Z", limit=0)


# --- late marks and catch-up --------------------------------------------


def test_weekly_late_mark_settles_missed_weeks(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, cadence="weekly", weekday=0)
    sub_id = int(created["id"])  # due Monday 2026-12-28, covers Dec 21-27
    subs.mark_run(sconn, sub_id, at="2026-12-28T06:00:00Z")
    # Three Mondays pass; one late mark ledgers the whole stretch.
    due = subs.due_subscriptions(sconn, at="2027-01-20T05:00:00Z")
    assert due[0]["period_start"] == "2026-12-28"
    assert due[0]["period_end"] == "2027-01-03"
    run = subs.mark_run(sconn, sub_id, at="2027-01-20T05:00:00Z")
    assert (run["period_start"], run["period_end"]) == ("2026-12-28", "2027-01-03")
    assert run["next_due_at"] == "2027-01-25T06:00:00Z"
    run = subs.mark_run(sconn, sub_id, at="2027-01-25T06:00:00Z")
    # The next period stretches back over the unmarked weeks.
    assert (run["period_start"], run["period_end"]) == ("2027-01-04", "2027-01-24")
    assert len(subs.list_runs(sconn, subscription_id=sub_id)) == 3


def test_monthly_late_mark_settles_missed_months(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, cadence="monthly", day_of_month=31, at="2027-01-30T05:00:00Z")
    sub_id = int(created["id"])  # due Jan 31
    subs.mark_run(sconn, sub_id, at="2027-01-31T06:00:00Z")
    # February (clamped) and March pass unmarked.
    run = subs.mark_run(sconn, sub_id, at="2027-04-15T06:00:00Z")
    assert (run["period_start"], run["period_end"]) == ("2027-01-31", "2027-02-27")
    assert run["next_due_at"] == "2027-04-30T06:00:00Z"
    run = subs.mark_run(sconn, sub_id, at="2027-04-30T06:00:00Z")
    assert (run["period_start"], run["period_end"]) == ("2027-02-28", "2027-04-29")
    assert run["next_due_at"] == "2027-05-31T06:00:00Z"


def test_mark_run_exactly_at_due_and_note_bounds(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    with pytest.raises(StateError, match="not due until"):
        subs.mark_run(sconn, sub_id, at="2026-12-26T05:59:59Z")
    run = subs.mark_run(sconn, sub_id, at="2026-12-26T06:00:00Z", note="  sent  ")
    assert run["note"] == "sent"
    with pytest.raises(ValidationError, match="note"):
        subs.mark_run(sconn, sub_id, at="2026-12-27T06:00:00Z", note="x" * 501)


def test_seeded_daily_late_marks_tile(sconn: sqlite3.Connection) -> None:
    # Random operator lateness: whatever the delay, ledger periods
    # tile with no gap or overlap and the schedule stays ahead.
    rng = random.Random(20261226)
    created = subscribe(sconn)
    sub_id = int(created["id"])
    due = datetime(2026, 12, 26, 6, tzinfo=UTC)
    previous_end: date | None = None
    for _ in range(40):
        ran = due + timedelta(days=rng.randrange(0, 10), hours=rng.randrange(0, 12))
        run = subs.mark_run(sconn, sub_id, at=ran.strftime("%Y-%m-%dT%H:%M:%SZ"), actor="ops")
        start = date.fromisoformat(str(run["period_start"]))
        end = date.fromisoformat(str(run["period_end"]))
        assert start <= end
        if previous_end is not None:
            assert start == previous_end + timedelta(days=1)
        previous_end = end
        due = parse_ts(str(run["next_due_at"]))
        assert due > ran
        assert (due.hour, due.minute) == (6, 0)
    assert len(subs.list_runs(sconn, subscription_id=sub_id, limit=100)) == 40


def test_service_monthly_dom31_tiles_for_fourteen_months(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, cadence="monthly", day_of_month=31, at="2026-12-30T05:00:00Z")
    sub_id = int(created["id"])
    due = str(created["next_due_at"])
    assert due == "2026-12-31T06:00:00Z"
    previous_end: date | None = None
    for _ in range(14):
        run = subs.mark_run(sconn, sub_id, at=due)
        start = date.fromisoformat(str(run["period_start"]))
        end = date.fromisoformat(str(run["period_end"]))
        if previous_end is not None:
            assert start == previous_end + timedelta(days=1)
        previous_end = end
        due = str(run["next_due_at"])
    # Fourteen monthly runs from Dec 2026 land due in Feb 2028,
    # clamped to the leap month-end.
    assert due == "2028-02-29T06:00:00Z"


# --- pause / resume edges -------------------------------------------------


def test_resume_exactly_at_send_time(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    subs.pause_subscription(sconn, sub_id, at="2026-12-26T05:30:00Z")
    # Resuming on the send moment itself schedules strictly after it.
    resumed = subs.resume_subscription(sconn, sub_id, at="2026-12-27T06:00:00Z")
    assert resumed["next_due_at"] == "2026-12-28T06:00:00Z"
    # Idempotent resume later does not move the schedule.
    again = subs.resume_subscription(sconn, sub_id, at="2026-12-27T12:00:00Z")
    assert again["next_due_at"] == "2026-12-28T06:00:00Z"


def test_resume_monthly_after_long_pause(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn, cadence="monthly", day_of_month=31, at="2027-01-30T05:00:00Z")
    sub_id = int(created["id"])
    subs.mark_run(sconn, sub_id, at="2027-01-31T06:00:00Z")  # covers to Jan 30
    subs.pause_subscription(sconn, sub_id, at="2027-02-01T06:00:00Z")
    resumed = subs.resume_subscription(sconn, sub_id, at="2027-04-15T06:00:00Z")
    assert resumed["next_due_at"] == "2027-04-30T06:00:00Z"  # clamped April
    run = subs.mark_run(sconn, sub_id, at="2027-04-30T06:00:00Z")
    # Paused months are skipped, not caught up: the run covers
    # only the current monthly period, leaving the paused gap
    # (February and March) out of the ledger.
    assert (run["period_start"], run["period_end"]) == ("2027-03-31", "2027-04-29")


def test_pause_resume_moment_validation(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    for bad in ("", "2026-12-26T05:00:00", "not-a-time"):
        with pytest.raises(ValidationError, match="at"):
            subs.pause_subscription(sconn, sub_id, at=bad)
        with pytest.raises(ValidationError, match="at"):
            subs.resume_subscription(sconn, sub_id, at=bad)
    assert subs.get_subscription(sconn, sub_id)["status"] == "active"
    # A bare date is midnight UTC by the shared timestamp contract.
    paused = subs.pause_subscription(sconn, sub_id, at="2026-12-27")
    assert paused["updated_at"] == "2026-12-27T00:00:00Z"


# --- run ledger listing ----------------------------------------------------


def test_list_runs_pagination_and_order(sconn: sqlite3.Connection) -> None:
    created = subscribe(sconn)
    sub_id = int(created["id"])
    other = subscribe(sconn, name="other daily")
    other_id = int(other["id"])
    for day in (26, 27, 28):
        subs.mark_run(sconn, sub_id, at=f"2026-12-{day}T06:00:00Z")
    subs.mark_run(sconn, other_id, at="2026-12-26T07:00:00Z")
    runs = subs.list_runs(sconn)
    assert [run["ran_at"] for run in runs] == [
        "2026-12-28T06:00:00Z",
        "2026-12-27T06:00:00Z",
        "2026-12-26T07:00:00Z",
        "2026-12-26T06:00:00Z",
    ]
    page = subs.list_runs(sconn, subscription_id=sub_id, limit=2, offset=1)
    assert [run["period_end"] for run in page] == ["2026-12-26", "2026-12-25"]
    assert subs.list_runs(sconn, subscription_id=sub_id, limit=2, offset=3) == []
    with pytest.raises(ValidationError, match="limit"):
        subs.list_runs(sconn, limit=0)
    with pytest.raises(ValidationError, match="offset"):
        subs.list_runs(sconn, offset=-1)
