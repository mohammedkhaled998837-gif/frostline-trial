"""Deep boundary tests for coverage, swaps, and seeded roster models."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest

from frostline import labour, scheduling, scheduling_reports, scheduling_requests
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.labour_schema import apply_labour_schema
from frostline.scheduling_schema import apply_scheduling_schema

WORK = {
    "kind": "work",
    "start_minute": 360,
    "duration_minutes": 600,
    "break_minutes": 30,
    "role": "picker",
}
REST = {"kind": "rest"}


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_labour_schema(conn)
    apply_scheduling_schema(conn)
    labour.create_worker(conn, code="W-01", name="Sam Picker", role="picker")
    labour.create_worker(conn, code="W-02", name="Jo Picker", role="picker")
    yield conn


def pattern(conn: sqlite3.Connection, code: str, days: list[dict[str, Any]]) -> dict[str, Any]:
    return scheduling.create_pattern(conn, code=code, name=code, days=days)


def roster(
    conn: sqlite3.Connection,
    worker: str,
    code: str,
    *,
    anchor: str,
    start: str,
    end: str,
) -> dict[str, Any]:
    assignment = scheduling.assign_pattern(conn, worker, code, starts_on=anchor)
    return scheduling.generate_roster(
        conn, int(assignment["id"]), period_start=start, period_end=end
    )


def test_coverage_surplus_and_excluded_requirements(sconn: sqlite3.Connection) -> None:
    # Monday 2027-01-04: two pickers at 06:00 against a requirement of one.
    for worker in ("W-01", "W-02"):
        scheduling.add_roster_entry(
            sconn,
            worker,
            work_date="2027-01-04",
            start_minute=360,
            duration_minutes=600,
            role="picker",
        )
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="monday", start_minute=360, required_headcount=1, role="picker"
    )
    # Zero-headcount and inactive requirements produce no rows.
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="tuesday", start_minute=360, required_headcount=0, role="picker"
    )
    scheduling_reports.set_coverage_requirement(
        sconn,
        weekday="wednesday",
        start_minute=360,
        required_headcount=3,
        role="picker",
        active=False,
    )
    # Thursday needs a driver; the picker rostered then does not count.
    scheduling.add_roster_entry(
        sconn,
        "W-01",
        work_date="2027-01-07",
        start_minute=360,
        duration_minutes=600,
        role="picker",
    )
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="thursday", start_minute=360, required_headcount=1, role="driver"
    )
    # Friday 06:30 start does not cover a 06:00 requirement.
    scheduling.add_roster_entry(
        sconn,
        "W-01",
        work_date="2027-01-08",
        start_minute=390,
        duration_minutes=600,
        role="picker",
    )
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="friday", start_minute=360, required_headcount=1, role="picker"
    )
    report = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-01-10"
    )
    rows = {row["date"]: row for row in report["rows"]}
    assert sorted(rows) == ["2027-01-04", "2027-01-07", "2027-01-08"]
    assert rows["2027-01-04"]["surplus"] == 1
    assert rows["2027-01-04"]["shortfall"] == 0
    assert rows["2027-01-07"]["scheduled_headcount"] == 0
    assert rows["2027-01-08"]["shortfall"] == 1
    assert report["total_surplus"] == 1
    assert report["total_shortfall"] == 2
    assert report["shortfall_rows"] == 2
    only = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-01-10", only_shortfalls=True
    )
    assert [row["date"] for row in only["rows"]] == ["2027-01-07", "2027-01-08"]
    assert only["total_surplus"] == 0


def test_coverage_night_shift_and_bounds(sconn: sqlite3.Connection) -> None:
    # A Monday 22:00 night shift counts against Monday, its work_date.
    scheduling.add_roster_entry(
        sconn,
        "W-01",
        work_date="2027-01-04",
        start_minute=1320,
        duration_minutes=480,
        role="picker",
    )
    scheduling_reports.set_coverage_requirement(
        sconn, weekday=0, start_minute=1320, required_headcount=1, role="picker"
    )
    report = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-04-05"
    )
    # 92 inclusive days is the longest coverage scan allowed.
    assert report["rows"][0]["date"] == "2027-01-04"
    assert report["rows"][0]["shortfall"] == 0
    with pytest.raises(ValidationError, match="longer than 92"):
        scheduling_reports.coverage_report(
            sconn, period_start="2027-01-04", period_end="2027-04-06"
        )
    with pytest.raises(ValidationError):
        scheduling_reports.set_coverage_requirement(
            sconn, weekday=7, start_minute=360, required_headcount=1
        )
    with pytest.raises(ValidationError):
        scheduling_reports.set_coverage_requirement(
            sconn,
            weekday=True,
            start_minute=360,
            required_headcount=1,  # type: ignore[arg-type]
        )
    scheduling_reports.set_coverage_requirement(
        sconn, weekday=1, start_minute=360, required_headcount=1000
    )
    with pytest.raises(ValidationError):
        scheduling_reports.set_coverage_requirement(
            sconn, weekday=1, start_minute=360, required_headcount=1001
        )


def test_swap_approval_overlap_and_same_time(sconn: sqlite3.Connection) -> None:
    mine = scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-04", start_minute=360, duration_minutes=600
    )
    theirs = scheduling.add_roster_entry(
        sconn, "W-02", work_date="2027-01-05", start_minute=360, duration_minutes=600
    )
    swap = scheduling_requests.request_swap(sconn, int(mine["id"]), int(theirs["id"]))
    # W-01 then takes an ad-hoc shift overlapping the one they would gain.
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-05", start_minute=480, duration_minutes=240
    )
    with pytest.raises(ConflictError, match="overlapping"):
        scheduling_requests.approve_swap(sconn, str(swap["number"]))
    cancelled = scheduling_requests.cancel_swap(sconn, str(swap["number"]))
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError, match="cannot be decided again"):
        scheduling_requests.approve_swap(sconn, str(swap["number"]))
    # Entries at identical times exchange cleanly.
    a = scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-11", start_minute=360, duration_minutes=600
    )
    b = scheduling.add_roster_entry(
        sconn, "W-02", work_date="2027-01-11", start_minute=360, duration_minutes=600
    )
    same = scheduling_requests.request_swap(sconn, int(a["id"]), int(b["id"]))
    scheduling_requests.approve_swap(sconn, str(same["number"]))
    assert scheduling.get_roster_entry(sconn, int(a["id"]))["worker_code"] == "W-02"
    assert scheduling.get_roster_entry(sconn, int(b["id"]))["worker_code"] == "W-01"
    with pytest.raises(ValidationError, match="two different"):
        scheduling_requests.request_swap(sconn, int(a["id"]), int(a["id"]))


def test_seeded_roster_and_leave_model(sconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    days: list[dict[str, Any]] = []
    for _ in range(7):
        if rng.random() < 0.3:
            days.append(dict(REST))
        else:
            days.append(
                {
                    "kind": "work",
                    "start_minute": rng.choice([0, 360, 840, 1320]),
                    "duration_minutes": rng.choice([240, 480, 600]),
                    "break_minutes": 30,
                    "role": "picker",
                }
            )
    if all(day["kind"] == "rest" for day in days):
        days[0] = dict(WORK)
    pattern(sconn, "SEEDED", days)
    anchor = date(2027, 1, 4)
    generated = roster(
        sconn,
        "W-01",
        "SEEDED",
        anchor=anchor.isoformat(),
        start=anchor.isoformat(),
        end=(anchor + timedelta(days=89)).isoformat(),
    )
    # Model the generation: a work day whose window overlaps an
    # already-created entry (a night shift running into an early
    # start) is skipped as a conflict, not created.
    expected_dates = []
    expected_paid = 0
    windows: list[tuple[int, int]] = []
    conflict_dates = []
    work_days = 0
    for offset in range(90):
        spec = days[offset % 7]
        if spec["kind"] != "work":
            continue
        work_days += 1
        start = offset * 1440 + int(spec["start_minute"])
        end = start + int(spec["duration_minutes"])
        if any(start < other_end and other_start < end for other_start, other_end in windows):
            conflict_dates.append((anchor + timedelta(days=offset)).isoformat())
            continue
        windows.append((start, end))
        expected_dates.append((anchor + timedelta(days=offset)).isoformat())
        expected_paid += int(spec["duration_minutes"]) - 30
    assert [e["work_date"] for e in generated["entries"]] == expected_dates
    assert [c["work_date"] for c in generated["conflicts"]] == conflict_dates
    assert sum(int(e["paid_minutes"]) for e in generated["entries"]) == expected_paid
    assert generated["rest_days"] == 90 - work_days
    # Approving leave over a window marks exactly the entries inside it.
    leave_start = anchor + timedelta(days=20)
    leave_end = anchor + timedelta(days=34)
    leave = scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="sick",
        starts_on=leave_start.isoformat(),
        ends_on=leave_end.isoformat(),
        minutes=480,
    )
    inside = [d for d in expected_dates if leave_start.isoformat() <= d <= leave_end.isoformat()]
    assert len(leave["conflicting_entry_ids"]) == len(inside)
    approved = scheduling_requests.approve_leave(sconn, str(leave["number"]))
    assert approved["entries_marked_leave"] == len(inside)
    marked = scheduling.list_roster_entries(sconn, worker_code="W-01", status="leave")
    assert [e["work_date"] for e in marked] == inside
