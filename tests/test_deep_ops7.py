"""Deep boundary tests for rota cycles, leave balances, and coverage."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from frostline import labour, scheduling, scheduling_requests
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
    labour.create_worker(conn, code="W-03", name="Kit Picker", role="picker")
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


def test_pattern_cycle_length_bounds(sconn: sqlite3.Connection) -> None:
    single = pattern(sconn, "DAILY", [WORK])
    assert single["cycle_days"] == 1
    longest = pattern(sconn, "LONG", [WORK] + [REST] * 55)
    assert longest["cycle_days"] == 56
    assert longest["work_days_per_cycle"] == 1
    with pytest.raises(ValidationError, match="1 to 56"):
        pattern(sconn, "TOO-LONG", [WORK] + [REST] * 56)
    generated = roster(
        sconn, "W-01", "DAILY", anchor="2027-01-04", start="2027-01-04", end="2027-01-10"
    )
    assert generated["created_count"] == 7
    assert generated["rest_days"] == 0


def test_pattern_day_spec_edges(sconn: sqlite3.Connection) -> None:
    # Last minute of the day, one minute long: ends at midnight.
    pattern(
        sconn,
        "LATE",
        [{"kind": "work", "start_minute": 1439, "duration_minutes": 1, "role": "picker"}],
    )
    generated = roster(
        sconn, "W-01", "LATE", anchor="2027-01-04", start="2027-01-04", end="2027-01-04"
    )
    entry = generated["entries"][0]
    assert entry["starts_at"] == "2027-01-04T23:59:00Z"
    assert entry["ends_at"] == "2027-01-05T00:00:00Z"
    assert entry["paid_minutes"] == 1
    # A full-day shift with all but one minute on break pays one minute.
    pattern(
        sconn,
        "FULL",
        [
            {
                "kind": "work",
                "start_minute": 0,
                "duration_minutes": 1440,
                "break_minutes": 1439,
            }
        ],
    )
    generated = roster(
        sconn, "W-02", "FULL", anchor="2027-01-04", start="2027-01-04", end="2027-01-04"
    )
    assert generated["entries"][0]["paid_minutes"] == 1
    assert generated["entries"][0]["ends_at"] == "2027-01-05T00:00:00Z"
    for code, day in [
        ("B1", {"kind": "work", "start_minute": 1440, "duration_minutes": 60}),
        ("B2", {"kind": "work", "start_minute": 0, "duration_minutes": 0}),
        ("B3", {"kind": "work", "start_minute": 0, "duration_minutes": 1441}),
        ("B4", {"kind": "work", "start_minute": True, "duration_minutes": 60}),
        ("B5", {"kind": "work", "start_minute": 0, "duration_minutes": 60, "break_minutes": -1}),
    ]:
        with pytest.raises(ValidationError):
            pattern(sconn, code, [day])


def test_night_shift_pattern_crosses_year(sconn: sqlite3.Connection) -> None:
    night = {
        "kind": "work",
        "start_minute": 1320,
        "duration_minutes": 480,
        "break_minutes": 30,
        "role": "picker",
    }
    pattern(sconn, "NIGHT", [night, REST])
    generated = roster(
        sconn, "W-01", "NIGHT", anchor="2026-12-31", start="2026-12-31", end="2027-01-04"
    )
    assert [e["work_date"] for e in generated["entries"]] == [
        "2026-12-31",
        "2027-01-02",
        "2027-01-04",
    ]
    first = generated["entries"][0]
    assert first["starts_at"] == "2026-12-31T22:00:00Z"
    assert first["ends_at"] == "2027-01-01T06:00:00Z"
    assert generated["rest_days"] == 2


def test_generate_mid_cycle_keeps_anchor_phase(sconn: sqlite3.Connection) -> None:
    pattern(sconn, "D4", [WORK] * 4 + [REST] * 4)
    # Anchor Mon 2027-01-04: work 4-7, rest 8-11, work 12-15.
    generated = roster(
        sconn, "W-01", "D4", anchor="2027-01-04", start="2027-01-06", end="2027-01-13"
    )
    assert [e["work_date"] for e in generated["entries"]] == [
        "2027-01-06",
        "2027-01-07",
        "2027-01-12",
        "2027-01-13",
    ]
    assert generated["rest_days"] == 4
    # A second worker anchored two days later is out of phase.
    other = roster(sconn, "W-02", "D4", anchor="2027-01-06", start="2027-01-06", end="2027-01-13")
    assert [e["work_date"] for e in other["entries"]] == [
        "2027-01-06",
        "2027-01-07",
        "2027-01-08",
        "2027-01-09",
    ]


def test_generate_period_and_assignment_end_bounds(sconn: sqlite3.Connection) -> None:
    pattern(sconn, "DAILY", [WORK])
    assignment = scheduling.assign_pattern(
        sconn, "W-01", "DAILY", starts_on="2027-01-04", ends_on="2028-01-04"
    )
    # 366 inclusive days is the longest generation allowed.
    generated = scheduling.generate_roster(
        sconn, int(assignment["id"]), period_start="2027-01-04", period_end="2028-01-04"
    )
    assert generated["created_count"] == 366
    with pytest.raises(ValidationError, match="longer than 366"):
        scheduling.generate_roster(
            sconn, int(assignment["id"]), period_start="2027-01-04", period_end="2028-01-05"
        )
    # One day past the assignment end is refused even inside the cap.
    short = scheduling.assign_pattern(
        sconn, "W-02", "DAILY", starts_on="2027-01-04", ends_on="2027-01-04"
    )
    one = scheduling.generate_roster(
        sconn, int(short["id"]), period_start="2027-01-04", period_end="2027-01-04"
    )
    assert one["created_count"] == 1
    with pytest.raises(ValidationError, match="after the assignment end"):
        scheduling.generate_roster(
            sconn, int(short["id"]), period_start="2027-01-05", period_end="2027-01-05"
        )


def test_roster_across_leap_day(sconn: sqlite3.Connection) -> None:
    pattern(sconn, "ALT", [WORK, REST])
    generated = roster(
        sconn, "W-01", "ALT", anchor="2028-02-28", start="2028-02-28", end="2028-03-02"
    )
    # 2028 is a leap year: Feb 28 work, Feb 29 rest, Mar 1 work, Mar 2 rest.
    assert [e["work_date"] for e in generated["entries"]] == ["2028-02-28", "2028-03-01"]
    assert generated["rest_days"] == 2


def test_touching_entries_do_not_overlap(sconn: sqlite3.Connection) -> None:
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-04", start_minute=360, duration_minutes=600
    )
    # Starts the minute the first ends: no overlap.
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-04", start_minute=960, duration_minutes=60
    )
    with pytest.raises(ConflictError, match="overlapping"):
        scheduling.add_roster_entry(
            sconn, "W-01", work_date="2027-01-04", start_minute=959, duration_minutes=60
        )
    with pytest.raises(ConflictError, match="overlapping"):
        scheduling.add_roster_entry(
            sconn, "W-01", work_date="2027-01-04", start_minute=300, duration_minutes=61
        )
    # Ending exactly when the first starts is also clear.
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-04", start_minute=300, duration_minutes=60
    )


def test_assignment_inclusive_overlap_edges(sconn: sqlite3.Connection) -> None:
    pattern(sconn, "D4", [WORK] * 4 + [REST] * 4)
    scheduling.assign_pattern(sconn, "W-01", "D4", starts_on="2027-01-04", ends_on="2027-03-31")
    # Starting on the last day of the existing window overlaps it.
    with pytest.raises(ConflictError, match="already has active assignment"):
        scheduling.assign_pattern(sconn, "W-01", "D4", starts_on="2027-03-31")
    scheduling.assign_pattern(sconn, "W-01", "D4", starts_on="2027-04-01", ends_on="2027-04-01")
    with pytest.raises(ValidationError, match="before its start"):
        scheduling.assign_pattern(sconn, "W-02", "D4", starts_on="2027-04-02", ends_on="2027-04-01")


def test_leave_balance_exact_cover(sconn: sqlite3.Connection) -> None:
    scheduling_requests.adjust_leave_balance(
        sconn, "W-01", kind="annual", minutes=960, note="opening balance"
    )
    leave = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-02-01", ends_on="2027-02-02", minutes=960
    )
    approved = scheduling_requests.approve_leave(sconn, str(leave["number"]))
    assert approved["balance_minutes"] == 0
    one_more = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-03-01", ends_on="2027-03-01", minutes=1
    )
    with pytest.raises(ConflictError, match="insufficient annual"):
        scheduling_requests.approve_leave(sconn, str(one_more["number"]))
    # The refused approval left the request pending and the ledger alone.
    assert scheduling_requests.get_leave_request(sconn, str(one_more["number"]))["status"] == (
        "pending"
    )
    assert scheduling_requests.leave_balance(sconn, "W-01")["used_minutes"] == 960


def test_approved_leave_adjacency(sconn: sqlite3.Connection) -> None:
    first = scheduling_requests.request_leave(
        sconn, "W-01", kind="sick", starts_on="2027-01-05", ends_on="2027-01-06", minutes=60
    )
    scheduling_requests.approve_leave(sconn, str(first["number"]))
    # Starting the day after the approved range ends is fine.
    nxt = scheduling_requests.request_leave(
        sconn, "W-01", kind="sick", starts_on="2027-01-07", ends_on="2027-01-07", minutes=60
    )
    scheduling_requests.approve_leave(sconn, str(nxt["number"]))
    # Sharing a single day with either range is an overlap.
    clash = scheduling_requests.request_leave(
        sconn, "W-01", kind="other", starts_on="2027-01-06", ends_on="2027-01-07", minutes=60
    )
    with pytest.raises(ConflictError, match="already has approved leave"):
        scheduling_requests.approve_leave(sconn, str(clash["number"]))


def test_leave_decision_state_edges(sconn: sqlite3.Connection) -> None:
    leave = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-02-01", ends_on="2027-02-01", minutes=60
    )
    scheduling_requests.reject_leave(sconn, str(leave["number"]), reason="peak week")
    with pytest.raises(StateError, match="cannot be approved"):
        scheduling_requests.approve_leave(sconn, str(leave["number"]))
    with pytest.raises(StateError, match="cannot be cancelled"):
        scheduling_requests.cancel_leave(sconn, str(leave["number"]))
    pending = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-03-01", ends_on="2027-03-01", minutes=60
    )
    cancelled = scheduling_requests.cancel_leave(sconn, str(pending["number"]))
    assert cancelled["status"] == "cancelled"
    # Cancelling a pending request touches no ledger entry.
    balance = scheduling_requests.leave_balance(sconn, "W-01")
    assert balance["balance_minutes"] == 0
    assert balance["used_minutes"] == 0
    assert balance["reversed_minutes"] == 0
    with pytest.raises(StateError, match="cannot be cancelled"):
        scheduling_requests.cancel_leave(sconn, str(pending["number"]))
    with pytest.raises(ValidationError, match="before its start"):
        scheduling_requests.request_leave(
            sconn,
            "W-01",
            kind="annual",
            starts_on="2027-03-02",
            ends_on="2027-03-01",
            minutes=60,
        )
    with pytest.raises(ValidationError):
        scheduling_requests.request_leave(
            sconn,
            "W-01",
            kind="annual",
            starts_on="2027-03-01",
            ends_on="2027-03-01",
            minutes=0,
        )


def test_accrual_cap_exact_and_above_cap(sconn: sqlite3.Connection) -> None:
    scheduling_requests.set_leave_policy(
        sconn, "W-01", kind="annual", minutes_per_month=500, cap_minutes=1000
    )
    assert (
        scheduling_requests.run_leave_accrual(sconn, period="2027-01")["credited"][0]["minutes"]
        == 500
    )
    second = scheduling_requests.run_leave_accrual(sconn, period="2027-02")
    assert second["credited"][0]["minutes"] == 500
    assert second["credited"][0]["truncated_minutes"] == 0
    # Exactly at the cap: nothing credited, reported as at_cap.
    third = scheduling_requests.run_leave_accrual(sconn, period="2027-03")
    assert third["credited"] == []
    assert third["skipped"] == [{"worker_code": "W-01", "kind": "annual", "reason": "at_cap"}]
    # An adjustment may push the balance above the cap; accrual then
    # credits nothing rather than clawing minutes back.
    scheduling_requests.adjust_leave_balance(
        sconn, "W-01", kind="annual", minutes=200, note="carried over"
    )
    fourth = scheduling_requests.run_leave_accrual(sconn, period="2027-04")
    assert fourth["credited"] == []
    assert fourth["skipped"][0]["reason"] == "at_cap"
    assert scheduling_requests.leave_balance(sconn, "W-01")["balance_minutes"] == 1200
    # Using leave reopens room under the cap for the next month.
    leave = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-04-05", ends_on="2027-04-05", minutes=300
    )
    scheduling_requests.approve_leave(sconn, str(leave["number"]))
    fifth = scheduling_requests.run_leave_accrual(sconn, period="2027-05")
    assert fifth["credited"][0]["minutes"] == 100
    assert fifth["credited"][0]["truncated_minutes"] == 400
    assert fifth["credited"][0]["balance_minutes"] == 1000


def test_accrual_skips_inactive_and_left_but_not_suspended(
    sconn: sqlite3.Connection,
) -> None:
    scheduling_requests.set_leave_policy(
        sconn, "W-01", kind="annual", minutes_per_month=500, active=False
    )
    scheduling_requests.set_leave_policy(sconn, "W-02", kind="annual", minutes_per_month=500)
    scheduling_requests.set_leave_policy(sconn, "W-03", kind="annual", minutes_per_month=500)
    labour.set_worker_status(sconn, "W-02", "left")
    labour.set_worker_status(sconn, "W-03", "suspended")
    result = scheduling_requests.run_leave_accrual(sconn, period="2027-01")
    assert [row["worker_code"] for row in result["credited"]] == ["W-03"]
    assert result["skipped"] == [{"worker_code": "W-02", "kind": "annual", "reason": "worker_left"}]
    # The inactive policy appears in neither list.
    assert scheduling_requests.leave_balance(sconn, "W-01")["balance_minutes"] == 0


def test_enforce_balance_overrides(sconn: sqlite3.Connection) -> None:
    # Annual leave with enforcement switched off may go negative.
    scheduling_requests.set_leave_policy(
        sconn, "W-01", kind="annual", minutes_per_month=0, enforce_balance=False
    )
    leave = scheduling_requests.request_leave(
        sconn, "W-01", kind="annual", starts_on="2027-02-01", ends_on="2027-02-01", minutes=480
    )
    approved = scheduling_requests.approve_leave(sconn, str(leave["number"]))
    assert approved["balance_minutes"] == -480
    # Sick leave with enforcement switched on refuses an empty balance.
    scheduling_requests.set_leave_policy(
        sconn, "W-02", kind="sick", minutes_per_month=0, enforce_balance=True
    )
    sick = scheduling_requests.request_leave(
        sconn, "W-02", kind="sick", starts_on="2027-02-01", ends_on="2027-02-01", minutes=60
    )
    with pytest.raises(ConflictError, match="insufficient sick"):
        scheduling_requests.approve_leave(sconn, str(sick["number"]))
    with pytest.raises(ValidationError, match="true or false"):
        scheduling_requests.set_leave_policy(
            sconn,
            "W-01",
            kind="annual",
            enforce_balance="yes",  # type: ignore[arg-type]
        )


def test_cancel_leave_restores_generated_leave_entry(sconn: sqlite3.Connection) -> None:
    pattern(sconn, "D4", [WORK] * 4 + [REST] * 4)
    leave = scheduling_requests.request_leave(
        sconn, "W-01", kind="sick", starts_on="2027-01-05", ends_on="2027-01-05", minutes=570
    )
    scheduling_requests.approve_leave(sconn, str(leave["number"]))
    generated = roster(
        sconn, "W-01", "D4", anchor="2027-01-04", start="2027-01-04", end="2027-01-07"
    )
    assert generated["on_leave"] == 1
    # Cancelling the leave stands the generated shift back up.
    scheduling_requests.cancel_leave(sconn, str(leave["number"]))
    entries = scheduling.list_roster_entries(sconn, worker_code="W-01", status="scheduled")
    assert [e["work_date"] for e in entries] == [
        "2027-01-04",
        "2027-01-05",
        "2027-01-06",
        "2027-01-07",
    ]
    assert scheduling_requests.leave_balance(sconn, "W-01", kind="sick")["balance_minutes"] == 0
