"""Boundary and seeded-invariant tests for labour and dock operations.

These pin the exact edges the service tests only sample: half-cent
pay rounding, the overtime threshold, break and shift-length caps,
task-window coverage, dock grace/detention/punctuality boundaries,
basis-point flooring, and period membership. Seeded runs replay an
independent model alongside the services and require agreement.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from fractions import Fraction

import pytest

from frostline import dock, dock_reports, labour, labour_reports, labour_tasks, sites
from frostline.dock_schema import apply_dock_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.labour_schema import apply_labour_schema

DAY = "2026-12-20"


@pytest.fixture()
def lconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_labour_schema(conn)
    labour.create_worker(
        conn, code="W-01", name="Sam Picker", role="picker", hourly_rate_cents=6000
    )
    yield conn


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    dock.create_carrier(conn, code="SLOWBOAT", name="Slow Boat Co")
    yield conn


def shift(conn: sqlite3.Connection, start: str, end: str, **kwargs: object) -> dict:
    # This site's labour policy, stated explicitly as the service
    # requires unless a test overrides one of the values.
    kwargs.setdefault("standard_minutes", 480)
    kwargs.setdefault("overtime_multiplier_bps", 15000)
    return labour.create_shift(conn, "W-01", starts_at=start, ends_at=end, **kwargs)  # type: ignore[arg-type]


def book(
    conn: sqlite3.Connection,
    start: str,
    end: str,
    *,
    carrier: str = "FASTHAUL",
    rate: int = 0,
) -> dict:
    return dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code=carrier,
        kind="receive",
        window_start=start,
        window_end=end,
        detention_rate_cents_per_minute=rate,
    )


# ---------------------------------------------------------------- labour pay


@pytest.mark.parametrize(
    ("rate_cents", "minutes", "expected"),
    [
        (30, 1, 1),  # exactly half a cent rounds up
        (90, 1, 2),  # 1.5 -> 2
        (89, 1, 1),  # 1.4833 -> 1, just under the half
        (91, 1, 2),  # 1.5167 -> 2, just over the half
        (150, 1, 3),  # 2.5 -> 3
        (149, 1, 2),  # 2.4833 -> 2
        (0, 480, 0),  # a zero rate stays zero however long
        (6000, 1, 100),  # exact division never gains a cent
    ],
)
def test_pay_half_cent_rounding_edges(rate_cents: int, minutes: int, expected: int) -> None:
    pay = labour.shift_pay_cents(
        duration_minutes=minutes,
        break_minutes=0,
        standard_minutes=480,
        overtime_multiplier_bps=15000,
        hourly_rate_cents=rate_cents,
    )
    assert pay["pay_cents"] == expected


def test_overtime_threshold_equality_and_first_minute() -> None:
    # 6000 cents/hour is exactly 100 cents a minute; overtime at 1.5x
    # is exactly 150, so every figure here is exact.
    at_threshold = labour.shift_pay_cents(
        duration_minutes=480,
        break_minutes=0,
        standard_minutes=480,
        overtime_multiplier_bps=15000,
        hourly_rate_cents=6000,
    )
    assert at_threshold["overtime_minutes"] == 0
    assert at_threshold["pay_cents"] == 48_000
    one_over = labour.shift_pay_cents(
        duration_minutes=481,
        break_minutes=0,
        standard_minutes=480,
        overtime_multiplier_bps=15000,
        hourly_rate_cents=6000,
    )
    assert one_over["standard_minutes_paid"] == 480
    assert one_over["overtime_minutes"] == 1
    assert one_over["pay_cents"] == 48_150
    one_under = labour.shift_pay_cents(
        duration_minutes=479,
        break_minutes=0,
        standard_minutes=480,
        overtime_multiplier_bps=15000,
        hourly_rate_cents=6000,
    )
    assert one_under["overtime_minutes"] == 0
    assert one_under["pay_cents"] == 47_900


def test_break_can_leave_one_paid_minute_but_not_zero(lconn: sqlite3.Connection) -> None:
    record = shift(lconn, f"{DAY}T06:00:00Z", f"{DAY}T07:01:00Z", break_minutes=60)
    assert record["paid_minutes"] == 1
    assert record["pay_cents"] == 100
    with pytest.raises(ValidationError, match="break"):
        shift(lconn, f"{DAY}T08:00:00Z", f"{DAY}T09:01:00Z", break_minutes=61)
    with pytest.raises(ValidationError):
        shift(lconn, f"{DAY}T10:00:00Z", f"{DAY}T11:00:00Z", break_minutes=-1)


def test_break_pushes_paid_time_under_overtime_threshold(
    lconn: sqlite3.Connection,
) -> None:
    # 510 rostered minutes with a 30-minute break is exactly the
    # 480 standard minutes: no overtime at all.
    record = shift(lconn, f"{DAY}T06:00:00Z", f"{DAY}T14:30:00Z", break_minutes=30)
    assert record["paid_minutes"] == 480
    assert record["overtime_minutes"] == 0
    # One minute less break and the last minute is overtime.
    record = shift(lconn, "2026-12-21T06:00:00Z", "2026-12-21T14:30:00Z", break_minutes=29)
    assert record["overtime_minutes"] == 1


def test_shift_length_cap_is_exactly_24_hours(lconn: sqlite3.Connection) -> None:
    record = shift(lconn, f"{DAY}T00:00:00Z", "2026-12-21T00:00:00Z")
    assert record["duration_minutes"] == 1440
    with pytest.raises(ValidationError, match="cannot exceed"):
        shift(lconn, "2026-12-22T00:00:00Z", "2026-12-23T00:01:00Z")


def test_overtime_multiplier_bounds(lconn: sqlite3.Connection) -> None:
    # 10000 bps is straight time for overtime minutes.
    record = shift(
        lconn,
        f"{DAY}T06:00:00Z",
        f"{DAY}T15:00:00Z",
        overtime_multiplier_bps=10_000,
    )
    assert record["overtime_minutes"] == 60
    assert record["pay_cents"] == 540 * 100
    with pytest.raises(ValidationError, match="overtime multiplier"):
        shift(
            lconn,
            "2026-12-21T06:00:00Z",
            "2026-12-21T15:00:00Z",
            overtime_multiplier_bps=9_999,
        )
    record = shift(
        lconn,
        "2026-12-21T06:00:00Z",
        "2026-12-21T15:00:00Z",
        overtime_multiplier_bps=100_000,
    )
    assert record["pay_cents"] == 480 * 100 + 60 * 1000
    with pytest.raises(ValidationError, match="overtime multiplier"):
        shift(
            lconn,
            "2026-12-22T06:00:00Z",
            "2026-12-22T15:00:00Z",
            overtime_multiplier_bps=100_001,
        )


def test_shift_adjacency_and_one_minute_overlap(lconn: sqlite3.Connection) -> None:
    shift(lconn, f"{DAY}T08:00:00Z", f"{DAY}T12:00:00Z")
    shift(lconn, f"{DAY}T12:00:00Z", f"{DAY}T16:00:00Z")  # adjacent after
    shift(lconn, f"{DAY}T04:00:00Z", f"{DAY}T08:00:00Z")  # adjacent before
    with pytest.raises(ConflictError, match="overlapping"):
        shift(lconn, f"{DAY}T15:59:00Z", f"{DAY}T17:00:00Z")
    with pytest.raises(ConflictError, match="overlapping"):
        shift(lconn, f"{DAY}T03:00:00Z", f"{DAY}T04:01:00Z")


def test_task_window_must_fit_shift_exactly(lconn: sqlite3.Connection) -> None:
    rostered = shift(lconn, f"{DAY}T06:00:00Z", f"{DAY}T14:00:00Z")

    def windowed(start: str, end: str) -> dict:
        return labour_tasks.create_task(
            lconn,
            kind="pick",
            title="Windowed pick",
            planned_minutes=30,
            window_start=start,
            window_end=end,
        )

    exact = windowed(f"{DAY}T06:00:00Z", f"{DAY}T14:00:00Z")
    assigned = labour_tasks.assign_task(lconn, exact["id"], "W-01", shift_id=rostered["id"])
    assert assigned["status"] == "assigned"
    early = windowed(f"{DAY}T05:59:00Z", f"{DAY}T07:00:00Z")
    with pytest.raises(ConflictError, match="does not cover"):
        labour_tasks.assign_task(lconn, early["id"], "W-01", shift_id=rostered["id"])
    late = windowed(f"{DAY}T13:00:00Z", f"{DAY}T14:01:00Z")
    with pytest.raises(ConflictError, match="does not cover"):
        labour_tasks.assign_task(lconn, late["id"], "W-01", shift_id=rostered["id"])


def test_task_window_one_minute_overlap_clashes(lconn: sqlite3.Connection) -> None:
    first = labour_tasks.create_task(
        lconn,
        kind="count",
        title="Count A1",
        planned_minutes=60,
        window_start=f"{DAY}T07:00:00Z",
        window_end=f"{DAY}T08:00:00Z",
    )
    labour_tasks.assign_task(lconn, first["id"], "W-01")
    touching = labour_tasks.create_task(
        lconn,
        kind="count",
        title="Count A2",
        planned_minutes=60,
        window_start=f"{DAY}T08:00:00Z",
        window_end=f"{DAY}T09:00:00Z",
    )
    labour_tasks.assign_task(lconn, touching["id"], "W-01")  # adjacency is clean
    overlapping = labour_tasks.create_task(
        lconn,
        kind="count",
        title="Count A3",
        planned_minutes=60,
        window_start=f"{DAY}T08:59:00Z",
        window_end=f"{DAY}T09:30:00Z",
    )
    with pytest.raises(ConflictError, match="overlapping"):
        labour_tasks.assign_task(lconn, overlapping["id"], "W-01")


def test_labour_cost_period_membership_by_start(lconn: sqlite3.Connection) -> None:
    # Starts in the last minute of the period: counted whole.
    shift(lconn, f"{DAY}T23:59:00Z", "2026-12-21T00:59:00Z")
    # Starts at the first minute after the period: not counted.
    shift(lconn, "2026-12-21T01:00:00Z", "2026-12-21T02:00:00Z")
    # Overnight shift starting the day before belongs to that day.
    shift(lconn, "2026-12-19T22:00:00Z", f"{DAY}T02:00:00Z")
    cost = labour_reports.labour_cost(lconn, since=DAY, until=DAY)
    assert cost["shifts"] == 1
    assert cost["paid_minutes"] == 60
    assert cost["pay_cents"] == 6000
    before = labour_reports.labour_cost(lconn, since="2026-12-19", until="2026-12-19")
    assert before["shifts"] == 1
    assert before["paid_minutes"] == 240


def test_throughput_basis_points_floor(lconn: sqlite3.Connection) -> None:
    task = labour_tasks.create_task(lconn, kind="pick", title="Quick pick", planned_minutes=3)
    labour_tasks.assign_task(lconn, task["id"], "W-01")
    labour_tasks.start_task(lconn, task["id"], started_at=f"{DAY}T07:00:00Z")
    labour_tasks.complete_task(lconn, task["id"], actual_minutes=2, completed_at=f"{DAY}T07:02:00Z")
    report = labour_reports.task_throughput(lconn, since=DAY, until=DAY)
    # 2/3 of plan is 6666.67 bps, reported floored, never rounded up.
    assert report["by_worker"][0]["actual_vs_planned_bps"] == 6666
    assert report["variance_minutes"] == -1


def test_unassigned_aging_bucket_boundaries(lconn: sqlite3.Connection) -> None:
    # Age is measured from created_at; seed the stamps directly so
    # each task sits exactly on a bucket edge relative to as_of.
    stamps = {
        "just under a day": "2026-12-19T12:01:00Z",
        "exactly a day": "2026-12-19T12:00:00Z",
        "exactly four days": "2026-12-16T12:00:00Z",
        "exactly eight days": "2026-12-12T12:00:00Z",
    }
    for title, stamp in stamps.items():
        task = labour_tasks.create_task(lconn, kind="count", title=title, planned_minutes=15)
        lconn.execute("UPDATE labour_tasks SET created_at = ? WHERE id = ?", (stamp, task["id"]))
    lconn.commit()
    report = labour_reports.unassigned_aging(lconn, as_of=f"{DAY}T12:00:00Z")
    assert report["buckets"] == {
        "under_1_day": 1,
        "days_1_3": 1,
        "days_4_7": 1,
        "over_7_days": 1,
    }
    ages = {task["title"]: task["age_minutes"] for task in report["tasks"]}
    assert ages["exactly a day"] == 24 * 60
    assert ages["exactly eight days"] == 8 * 24 * 60


def test_pay_matches_exact_fraction_model_seeded() -> None:
    rng = random.Random(20261226)
    for _ in range(300):
        duration = rng.randint(1, 1440)
        breaks = rng.randint(0, duration - 1)
        standard = rng.randint(1, 720)
        multiplier = rng.randint(10_000, 30_000)
        rate = rng.randint(0, 5000)
        pay = labour.shift_pay_cents(
            duration_minutes=duration,
            break_minutes=breaks,
            standard_minutes=standard,
            overtime_multiplier_bps=multiplier,
            hourly_rate_cents=rate,
        )
        paid = duration - breaks
        standard_paid = min(paid, standard)
        overtime = paid - standard_paid
        exact = Fraction(rate * (standard_paid * 10_000 + overtime * multiplier), 60 * 10_000)
        # Half-up: floor of (exact + 1/2), computed without floats.
        expected = (exact + Fraction(1, 2)).numerator // (exact + Fraction(1, 2)).denominator
        assert pay["paid_minutes"] == paid
        assert pay["standard_minutes_paid"] == standard_paid
        assert pay["overtime_minutes"] == overtime
        assert pay["pay_cents"] == expected
        # One more paid minute never reduces pay.
        longer = labour.shift_pay_cents(
            duration_minutes=duration + 1,
            break_minutes=breaks,
            standard_minutes=standard,
            overtime_multiplier_bps=multiplier,
            hourly_rate_cents=rate,
        )
        assert longer["pay_cents"] >= pay["pay_cents"]


def test_cost_report_reconciles_with_shift_list_seeded(
    lconn: sqlite3.Connection,
) -> None:
    rng = random.Random(7)
    labour.create_worker(
        lconn, code="W-02", name="Lee Counter", role="counter", hourly_rate_cents=1731
    )
    expected_pay = 0
    expected_paid = 0
    for index in range(12):
        code = "W-01" if index % 2 == 0 else "W-02"
        day = 1 + index
        hours = rng.randint(4, 12)
        breaks = rng.choice([0, 15, 30, 45])
        record = labour.create_shift(
            lconn,
            code,
            starts_at=f"2026-11-{day:02d}T06:00:00Z",
            ends_at=f"2026-11-{day:02d}T{6 + hours:02d}:00:00Z",
            standard_minutes=480,
            overtime_multiplier_bps=15000,
            break_minutes=breaks,
        )
        expected_pay += record["pay_cents"]
        expected_paid += record["paid_minutes"]
    cost = labour_reports.labour_cost(lconn, since="2026-11-01", until="2026-11-30")
    assert cost["shifts"] == 12
    assert cost["pay_cents"] == expected_pay
    assert cost["paid_minutes"] == expected_paid
    assert sum(w["pay_cents"] for w in cost["workers"]) == expected_pay


# ------------------------------------------------------------------ dock


def test_one_minute_window_and_one_minute_overlap(dconn: sqlite3.Connection) -> None:
    tiny = book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T08:01:00Z")
    assert tiny["window_minutes"] == 1
    with pytest.raises(ConflictError, match="already booked"):
        book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T09:00:00Z")
    book(dconn, f"{DAY}T08:01:00Z", f"{DAY}T09:00:00Z")  # adjacency still clean


def test_no_show_grace_boundary_to_the_second(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    with pytest.raises(StateError, match="grace"):
        dock.mark_no_show(dconn, appt["number"], as_of=f"{DAY}T10:29:59Z")
    marked = dock.mark_no_show(dconn, appt["number"], as_of=f"{DAY}T10:30:00Z")
    assert marked["status"] == "no_show"


@pytest.mark.parametrize(
    ("departed", "expected_minutes"),
    [
        (f"{DAY}T09:59:00Z", 0),  # leaves inside the window
        (f"{DAY}T10:00:00Z", 0),  # exactly at window end: no detention
        (f"{DAY}T10:00:01Z", 1),  # any started minute past the window bills
        (f"{DAY}T10:00:59Z", 1),
        (f"{DAY}T10:01:00Z", 1),
        (f"{DAY}T10:01:01Z", 2),
        (f"{DAY}T10:02:00Z", 2),
    ],
)
def test_detention_minute_boundaries(
    dconn: sqlite3.Connection, departed: str, expected_minutes: int
) -> None:
    appt = book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z", rate=85)
    dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T08:00:00Z")
    done = dock.complete(dconn, appt["number"], departed_at=departed)
    assert done["detention_minutes"] == expected_minutes
    assert done["detention_cents"] == expected_minutes * 85


def test_zero_rate_detention_still_counts_minutes(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T09:00:00Z", rate=0)
    dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T08:00:00Z")
    done = dock.complete(dconn, appt["number"], departed_at=f"{DAY}T09:45:00Z")
    assert done["detention_minutes"] == 45
    assert done["detention_cents"] == 0
    totals = dock_reports.detention_totals(dconn, since=DAY, until=DAY)
    assert totals["total_detention_minutes"] == 45
    assert totals["carriers"][0]["detained"] == 1


def _arrive(
    conn: sqlite3.Connection, start_hour: int, arrived: str, carrier: str = "FASTHAUL"
) -> None:
    appt = book(
        conn,
        f"{DAY}T{start_hour:02d}:00:00Z",
        f"{DAY}T{start_hour + 1:02d}:00:00Z",
        carrier=carrier,
    )
    dock.check_in(conn, appt["number"], arrived_at=arrived)
    dock.complete(conn, appt["number"], departed_at=arrived)


def test_punctuality_window_edges(dconn: sqlite3.Connection) -> None:
    _arrive(dconn, 6, f"{DAY}T05:44:00Z")  # 16 early: early
    _arrive(dconn, 8, f"{DAY}T07:45:00Z")  # exactly 15 early: on time
    _arrive(dconn, 10, f"{DAY}T11:00:00Z")  # exactly at window end: on time
    _arrive(dconn, 12, f"{DAY}T13:01:00Z")  # one minute past end: late
    report = dock_reports.carrier_punctuality(dconn, since=DAY, until=DAY)
    fast = report["carriers"][0]
    assert fast["arrivals"] == 4
    assert fast["early"] == 1
    assert fast["on_time"] == 2
    assert fast["late"] == 1
    assert fast["on_time_basis_points"] == 5000
    assert fast["total_variance_minutes"] == -16 - 15 + 60 + 61


def test_punctuality_basis_points_floor_and_no_arrivals(
    dconn: sqlite3.Connection,
) -> None:
    _arrive(dconn, 6, f"{DAY}T06:00:00Z")
    _arrive(dconn, 8, f"{DAY}T08:30:00Z")
    _arrive(dconn, 10, f"{DAY}T11:30:00Z")  # late
    book(dconn, f"{DAY}T14:00:00Z", f"{DAY}T15:00:00Z", carrier="SLOWBOAT")
    report = dock_reports.carrier_punctuality(dconn, since=DAY, until=DAY)
    by_code = {c["carrier_code"]: c for c in report["carriers"]}
    # 2 of 3 on time floors to 6666 bps.
    assert by_code["FASTHAUL"]["on_time_basis_points"] == 6666
    # A booked-but-never-arrived carrier has no rate, not a zero rate.
    assert by_code["SLOWBOAT"]["arrivals"] == 0
    assert by_code["SLOWBOAT"]["on_time_basis_points"] is None


def test_utilization_basis_points_floor_and_period_span(
    dconn: sqlite3.Connection,
) -> None:
    book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T08:07:00Z")
    one_day = dock_reports.door_utilization(dconn, since=DAY, until=DAY)
    door = one_day["doors"][0]
    assert door["booked_minutes"] == 7
    assert door["booked_basis_points"] == 7 * 10_000 // 1440  # 48, floored
    two_days = dock_reports.door_utilization(dconn, since=DAY, until="2026-12-21")
    assert two_days["period_minutes"] == 2880
    assert two_days["doors"][0]["booked_basis_points"] == 7 * 10_000 // 2880


def test_utilization_period_membership_by_window_start(
    dconn: sqlite3.Connection,
) -> None:
    # Starts before the period but runs into it: not counted.
    book(dconn, "2026-12-19T23:00:00Z", f"{DAY}T01:00:00Z")
    # Starts in the period's last hour: counted whole.
    book(dconn, f"{DAY}T23:00:00Z", "2026-12-21T01:00:00Z")
    # Starts the day after: not counted.
    book(dconn, "2026-12-21T08:00:00Z", "2026-12-21T09:00:00Z")
    report = dock_reports.door_utilization(dconn, since=DAY, until=DAY)
    door = report["doors"][0]
    assert door["appointments"] == 1
    assert door["booked_minutes"] == 120


def test_lifecycle_equal_stamps_are_allowed(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    checked = dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T08:00:00Z")
    assert checked["arrival_variance_minutes"] == 0
    dock.start_loading(dconn, appt["number"], started_at=f"{DAY}T08:00:00Z")
    done = dock.complete(dconn, appt["number"], departed_at=f"{DAY}T08:00:00Z")
    assert done["status"] == "completed"
    assert done["detention_minutes"] == 0
    report = dock_reports.door_utilization(dconn, since=DAY, until=DAY)
    assert report["doors"][0]["occupied_minutes"] == 0
    assert report["doors"][0]["booked_minutes"] == 120


def test_dock_reports_reconcile_seeded(dconn: sqlite3.Connection) -> None:
    rng = random.Random(99)
    expected_booked = 0
    expected_occupied = 0
    expected_detention_minutes = 0
    expected_detention_cents = 0
    hour = 0
    for _ in range(10):
        length = rng.choice([30, 45, 60, 90])
        start_minute = hour * 60
        end_minute = start_minute + length
        start = f"{DAY}T{start_minute // 60:02d}:{start_minute % 60:02d}:00Z"
        end = f"{DAY}T{end_minute // 60:02d}:{end_minute % 60:02d}:00Z"
        rate = rng.choice([0, 25, 85])
        appt = book(dconn, start, end, rate=rate)
        outcome = rng.choice(["completed", "completed", "cancelled", "no_show"])
        if outcome == "cancelled":
            dock.cancel(dconn, appt["number"])
        elif outcome == "no_show":
            grace_end = end_minute + 30
            dock.mark_no_show(
                dconn,
                appt["number"],
                as_of=f"{DAY}T{grace_end // 60:02d}:{grace_end % 60:02d}:00Z",
            )
        else:
            late_by = rng.choice([0, 5, 40])
            departed_minute = end_minute + late_by
            dock.check_in(dconn, appt["number"], arrived_at=start)
            dock.complete(
                dconn,
                appt["number"],
                departed_at=(f"{DAY}T{departed_minute // 60:02d}:{departed_minute % 60:02d}:00Z"),
            )
            expected_booked += length
            expected_occupied += length + late_by
            expected_detention_minutes += late_by
            expected_detention_cents += late_by * rate
        hour += 2
    utilization = dock_reports.door_utilization(dconn, since=DAY, until=DAY)
    door = utilization["doors"][0]
    assert door["appointments"] == 10
    assert door["booked_minutes"] == expected_booked
    assert door["occupied_minutes"] == expected_occupied
    assert door["no_shows"] + door["cancelled"] == 10 - sum(
        1 for a in dock_reports.list_appointments(dconn, status="completed")
    )
    totals = dock_reports.detention_totals(dconn, since=DAY, until=DAY)
    assert totals["total_detention_minutes"] == expected_detention_minutes
    assert totals["total_detention_cents"] == expected_detention_cents
