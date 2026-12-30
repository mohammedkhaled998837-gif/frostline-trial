"""Service tests for rota patterns, roster, swaps, leave, coverage."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any

import pytest

from frostline import labour, scheduling, scheduling_reports, scheduling_requests
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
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


def make_pattern(conn: sqlite3.Connection, code: str = "D4") -> dict[str, Any]:
    return scheduling.create_pattern(
        conn, code=code, name="Four on, four off", days=[WORK] * 4 + [REST] * 4
    )


def make_roster(conn: sqlite3.Connection, worker: str = "W-01") -> dict[str, Any]:
    make_pattern(conn)
    assignment = scheduling.assign_pattern(conn, worker, "D4", starts_on="2027-01-04")
    return scheduling.generate_roster(
        conn, int(assignment["id"]), period_start="2027-01-04", period_end="2027-01-11"
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    # Simulate a pre-migration database: once the builder wires the
    # migration the tables exist, so drop them to exercise the guard.
    apply_labour_schema(conn)
    apply_scheduling_schema(conn)
    for table in (
        "scheduling_coverage_requirements",
        "scheduling_leave_ledger",
        "scheduling_leave_policies",
        "scheduling_swap_requests",
        "scheduling_roster_entries",
        "scheduling_leave_requests",
        "scheduling_assignments",
        "scheduling_pattern_days",
        "scheduling_patterns",
    ):
        conn.execute(f"DROP TABLE {table}")
    with pytest.raises(DatabaseError, match="scheduling tables are missing"):
        scheduling.list_patterns(conn)
    apply_scheduling_schema(conn)
    apply_scheduling_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE scheduling_leave_ledger")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_scheduling_schema(conn)


def test_pattern_validation_and_retire(sconn: sqlite3.Connection) -> None:
    pattern = make_pattern(sconn)
    assert pattern["cycle_days"] == 8
    assert pattern["work_days_per_cycle"] == 4
    assert pattern["days"][0]["start_minute"] == 360
    assert pattern["days"][4]["kind"] == "rest"
    with pytest.raises(ConflictError, match="already exists"):
        make_pattern(sconn)
    with pytest.raises(ValidationError, match="at least one work day"):
        scheduling.create_pattern(sconn, code="OFF", name="Off", days=[REST, REST])
    with pytest.raises(ValidationError, match="break minutes"):
        scheduling.create_pattern(
            sconn,
            code="BAD",
            name="Bad",
            days=[{"kind": "work", "start_minute": 0, "duration_minutes": 60, "break_minutes": 60}],
        )
    with pytest.raises(ValidationError, match="cycle must be"):
        scheduling.create_pattern(sconn, code="EMPTY", name="Empty", days=[])
    retired = scheduling.retire_pattern(sconn, "D4")
    assert retired["status"] == "retired"
    assert scheduling.retire_pattern(sconn, "D4")["status"] == "retired"
    with pytest.raises(StateError, match="retired"):
        scheduling.assign_pattern(sconn, "W-01", "D4", starts_on="2027-01-04")
    with pytest.raises(NotFoundError):
        scheduling.get_pattern(sconn, "NOPE")


def test_assignment_overlap_and_end(sconn: sqlite3.Connection) -> None:
    make_pattern(sconn)
    scheduling.create_pattern(sconn, code="N2", name="Nights", days=[WORK, REST])
    first = scheduling.assign_pattern(
        sconn, "W-01", "D4", starts_on="2027-01-04", ends_on="2027-03-31"
    )
    with pytest.raises(ConflictError, match="already has active assignment"):
        scheduling.assign_pattern(sconn, "W-01", "N2", starts_on="2027-02-01")
    # A later, non-overlapping assignment is fine.
    scheduling.assign_pattern(sconn, "W-01", "N2", starts_on="2027-04-01")
    ended = scheduling.end_assignment(sconn, int(first["id"]), reason="rota change")
    assert ended["status"] == "ended"
    assert scheduling.end_assignment(sconn, int(first["id"]))["status"] == "ended"
    with pytest.raises(StateError, match="has ended"):
        scheduling.generate_roster(
            sconn, int(first["id"]), period_start="2027-01-04", period_end="2027-01-11"
        )
    labour.set_worker_status(sconn, "W-02", "suspended")
    with pytest.raises(StateError, match="suspended"):
        scheduling.assign_pattern(sconn, "W-02", "D4", starts_on="2027-01-04")


def test_generate_roster_idempotent_and_phase(sconn: sqlite3.Connection) -> None:
    generated = make_roster(sconn)
    assert generated["created_count"] == 4
    assert generated["rest_days"] == 4
    assert generated["conflicts"] == []
    first = generated["entries"][0]
    assert first["work_date"] == "2027-01-04"
    assert first["starts_at"] == "2027-01-04T06:00:00Z"
    assert first["ends_at"] == "2027-01-04T16:00:00Z"
    assert first["paid_minutes"] == 570
    again = scheduling.generate_roster(
        sconn,
        int(generated["assignment_id"]),
        period_start="2027-01-04",
        period_end="2027-01-11",
    )
    assert again["created_count"] == 0
    assert again["already_generated"] == 4
    # Next cycle starts again on day 12.
    nxt = scheduling.generate_roster(
        sconn,
        int(generated["assignment_id"]),
        period_start="2027-01-12",
        period_end="2027-01-12",
    )
    assert nxt["created_count"] == 1
    with pytest.raises(ValidationError, match="before the assignment anchor"):
        scheduling.generate_roster(
            sconn,
            int(generated["assignment_id"]),
            period_start="2027-01-01",
            period_end="2027-01-11",
        )


def test_generate_conflict_and_leave_marking(sconn: sqlite3.Connection) -> None:
    make_pattern(sconn)
    # Ad-hoc entry clashing with the first generated day.
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-04", start_minute=480, duration_minutes=240
    )
    assignment = scheduling.assign_pattern(sconn, "W-01", "D4", starts_on="2027-01-04")
    # Approved leave over the second work day (balance unenforced sick).
    leave = scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="sick",
        starts_on="2027-01-05",
        ends_on="2027-01-05",
        minutes=570,
    )
    scheduling_requests.approve_leave(sconn, str(leave["number"]))
    generated = scheduling.generate_roster(
        sconn, int(assignment["id"]), period_start="2027-01-04", period_end="2027-01-07"
    )
    assert generated["created_count"] == 3
    assert generated["on_leave"] == 1
    assert [c["work_date"] for c in generated["conflicts"]] == ["2027-01-04"]
    entries = scheduling.list_roster_entries(sconn, worker_code="W-01", status="leave")
    assert [e["work_date"] for e in entries] == ["2027-01-05"]


def test_ad_hoc_entry_guards_and_cancel(sconn: sqlite3.Connection) -> None:
    entry = scheduling.add_roster_entry(
        sconn,
        "W-01",
        work_date="2027-01-09",
        start_minute=1320,
        duration_minutes=480,
        role="picker",
    )
    # Night shift ends the next calendar day; work_date stays the start.
    assert entry["ends_at"] == "2027-01-10T06:00:00Z"
    with pytest.raises(ConflictError, match="overlapping"):
        scheduling.add_roster_entry(
            sconn, "W-01", work_date="2027-01-10", start_minute=300, duration_minutes=120
        )
    cancelled = scheduling.cancel_roster_entry(sconn, int(entry["id"]), reason="sick cover")
    assert cancelled["status"] == "cancelled"
    assert scheduling.cancel_roster_entry(sconn, int(entry["id"]))["status"] == "cancelled"
    # The slot is free again after cancellation.
    scheduling.add_roster_entry(
        sconn, "W-01", work_date="2027-01-09", start_minute=1320, duration_minutes=480
    )


def test_swap_lifecycle(sconn: sqlite3.Connection) -> None:
    generated = make_roster(sconn)
    mine = generated["entries"][0]
    theirs = scheduling.add_roster_entry(
        sconn,
        "W-02",
        work_date="2027-01-09",
        start_minute=360,
        duration_minutes=600,
        role="picker",
    )
    swap = scheduling_requests.request_swap(sconn, int(mine["id"]), int(theirs["id"]))
    assert swap["status"] == "pending"
    with pytest.raises(ConflictError, match="already pending"):
        scheduling_requests.request_swap(sconn, int(theirs["id"]), int(mine["id"]))
    approved = scheduling_requests.approve_swap(sconn, str(swap["number"]), decided_by="sup")
    assert approved["status"] == "approved"
    assert scheduling.get_roster_entry(sconn, int(mine["id"]))["worker_code"] == "W-02"
    assert scheduling.get_roster_entry(sconn, int(theirs["id"]))["worker_code"] == "W-01"
    with pytest.raises(StateError, match="cannot be decided again"):
        scheduling_requests.reject_swap(sconn, str(swap["number"]))
    with pytest.raises(ValidationError, match="different workers"):
        other = scheduling.add_roster_entry(
            sconn, "W-01", work_date="2027-01-20", start_minute=360, duration_minutes=600
        )
        scheduling_requests.request_swap(sconn, int(theirs["id"]), int(other["id"]))


def test_swap_approval_rechecks_leave(sconn: sqlite3.Connection) -> None:
    generated = make_roster(sconn)
    mine = generated["entries"][0]  # W-01 on 2027-01-04
    theirs = scheduling.add_roster_entry(
        sconn, "W-02", work_date="2027-01-09", start_minute=360, duration_minutes=600
    )
    swap = scheduling_requests.request_swap(sconn, int(mine["id"]), int(theirs["id"]))
    # W-02 then books approved leave over 2027-01-04.
    leave = scheduling_requests.request_leave(
        sconn,
        "W-02",
        kind="sick",
        starts_on="2027-01-04",
        ends_on="2027-01-04",
        minutes=570,
    )
    scheduling_requests.approve_leave(sconn, str(leave["number"]))
    with pytest.raises(ConflictError, match="approved leave"):
        scheduling_requests.approve_swap(sconn, str(swap["number"]))
    rejected = scheduling_requests.reject_swap(sconn, str(swap["number"]), reason="leave")
    assert rejected["status"] == "rejected"


def test_leave_balance_accrual_and_approval(sconn: sqlite3.Connection) -> None:
    generated = make_roster(sconn)
    scheduling_requests.set_leave_policy(
        sconn, "W-01", kind="annual", minutes_per_month=1000, cap_minutes=1500
    )
    first = scheduling_requests.run_leave_accrual(sconn, period="2027-01")
    assert first["credited"][0]["minutes"] == 1000
    repeat = scheduling_requests.run_leave_accrual(sconn, period="2027-01")
    assert repeat["credited"] == []
    assert repeat["skipped"][0]["reason"] == "already_accrued"
    second = scheduling_requests.run_leave_accrual(sconn, period="2027-02")
    assert second["credited"][0]["minutes"] == 500  # truncated at the cap
    assert second["credited"][0]["truncated_minutes"] == 500
    assert scheduling_requests.leave_balance(sconn, "W-01")["balance_minutes"] == 1500
    with pytest.raises(ValidationError, match="YYYY-MM"):
        scheduling_requests.run_leave_accrual(sconn, period="2027-13")

    leave = scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="annual",
        starts_on="2027-01-05",
        ends_on="2027-01-06",
        minutes=960,
    )
    assert leave["conflicting_entry_ids"] == [
        generated["entries"][1]["id"],
        generated["entries"][2]["id"],
    ]
    approved = scheduling_requests.approve_leave(sconn, str(leave["number"]), decided_by="sup")
    assert approved["entries_marked_leave"] == 2
    assert approved["balance_minutes"] == 540
    # Overlapping approved leave is refused.
    clash = scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="sick",
        starts_on="2027-01-06",
        ends_on="2027-01-06",
        minutes=60,
    )
    with pytest.raises(ConflictError, match="already has approved leave"):
        scheduling_requests.approve_leave(sconn, str(clash["number"]))
    # Enforced balance cannot cover a longer request.
    big = scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="annual",
        starts_on="2027-03-01",
        ends_on="2027-03-05",
        minutes=2400,
    )
    with pytest.raises(ConflictError, match="insufficient annual leave balance"):
        scheduling_requests.approve_leave(sconn, str(big["number"]))
    # Cancelling approved leave restores entries and the debit.
    cancelled = scheduling_requests.cancel_leave(sconn, str(leave["number"]))
    assert cancelled["status"] == "cancelled"
    assert scheduling_requests.leave_balance(sconn, "W-01")["balance_minutes"] == 1500
    restored = scheduling.list_roster_entries(sconn, worker_code="W-01", status="scheduled")
    assert len(restored) == 4


def test_leave_unenforced_and_adjustment(sconn: sqlite3.Connection) -> None:
    # Sick leave has no policy and is not balance-enforced by default.
    leave = scheduling_requests.request_leave(
        sconn,
        "W-02",
        kind="sick",
        starts_on="2027-01-04",
        ends_on="2027-01-04",
        minutes=570,
    )
    approved = scheduling_requests.approve_leave(sconn, str(leave["number"]))
    assert approved["balance_minutes"] == -570
    adjusted = scheduling_requests.adjust_leave_balance(
        sconn, "W-02", kind="sick", minutes=570, note="opening balance correction"
    )
    assert adjusted["balance_minutes"] == 0
    with pytest.raises(ValidationError, match="must not be zero"):
        scheduling_requests.adjust_leave_balance(sconn, "W-02", kind="sick", minutes=0)
    balances = scheduling_requests.leave_balances(sconn)
    assert any(b["worker_code"] == "W-02" and b["kind"] == "sick" for b in balances)


def test_coverage_report(sconn: sqlite3.Connection) -> None:
    make_roster(sconn)  # W-01 works Mon 2027-01-04 .. Thu 2027-01-07
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="monday", start_minute=360, required_headcount=2, role="picker"
    )
    scheduling_reports.set_coverage_requirement(
        sconn,
        weekday=1,
        start_minute=360,
        required_headcount=1,  # any role
    )
    report = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-01-10"
    )
    assert report["row_count"] == 2
    monday, tuesday = report["rows"]
    assert monday["scheduled_headcount"] == 1
    assert monday["shortfall"] == 1
    assert tuesday["scheduled_headcount"] == 1
    assert tuesday["shortfall"] == 0
    assert report["total_shortfall"] == 1
    only = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-01-10", only_shortfalls=True
    )
    assert [row["date"] for row in only["rows"]] == ["2027-01-04"]
    # Replacing a requirement replaces, never duplicates.
    scheduling_reports.set_coverage_requirement(
        sconn, weekday="monday", start_minute=360, required_headcount=1, role="picker"
    )
    assert len(scheduling_reports.list_coverage_requirements(sconn)) == 2
    fixed = scheduling_reports.coverage_report(
        sconn, period_start="2027-01-04", period_end="2027-01-04"
    )
    assert fixed["total_shortfall"] == 0


def test_pending_conflicts_report(sconn: sqlite3.Connection) -> None:
    generated = make_roster(sconn)
    scheduling_requests.request_leave(
        sconn,
        "W-01",
        kind="annual",
        starts_on="2027-01-05",
        ends_on="2027-01-06",
        minutes=960,
    )
    theirs = scheduling.add_roster_entry(
        sconn, "W-02", work_date="2027-01-09", start_minute=360, duration_minutes=600
    )
    swap = scheduling_requests.request_swap(
        sconn, int(generated["entries"][0]["id"]), int(theirs["id"])
    )
    scheduling.cancel_roster_entry(sconn, int(theirs["id"]), reason="no longer needed")
    report = scheduling_reports.pending_conflicts_report(sconn)
    assert report["pending_leave"][0]["conflicting_entries"] == 2
    assert report["pending_swaps"][0]["number"] == swap["number"]
    assert report["pending_swaps"][0]["stale"] is True
    with pytest.raises(StateError, match="cannot be swapped"):
        scheduling_requests.approve_swap(sconn, str(swap["number"]))
