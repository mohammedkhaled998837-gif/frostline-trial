"""Adversarial review round 14: scheduling, assets, service desk.

Each defect test was proven failing against the round-14 code before
the fix; the race guards pin behaviour that was already sound.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    assets,
    assets_reports,
    catalog,
    labour,
    scheduling,
    scheduling_reports,
    scheduling_requests,
    servicedesk,
    servicedesk_reports,
    sites,
)
from frostline import db as db_module
from frostline.commands_scheduling import _parse_day
from frostline.errors import (
    ConflictError,
    FrostlineError,
    StateError,
    ValidationError,
)
from frostline.scheduling_cli_leave import parse_clock

WORK = {
    "kind": "work",
    "start_minute": 360,
    "duration_minutes": 600,
    "break_minutes": 30,
    "role": "picker",
}


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    for code in ("W-01", "W-02", "W-03"):
        labour.create_worker(conn, code=code, name=f"Worker {code}", role="picker")
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    sites.create_site(conn, code="NORTH", name="North depot")
    sites.create_site(conn, code="SOUTH", name="South depot")
    yield conn


def entry(
    conn: sqlite3.Connection, worker: str, work_date: str, start: int = 360
) -> dict[str, Any]:
    return scheduling.add_roster_entry(
        conn, worker, work_date=work_date, start_minute=start, duration_minutes=600
    )


def asset(conn: sqlite3.Connection, code: str = "COMP-01", **kwargs: object) -> dict[str, Any]:
    defaults: dict[str, object] = {
        "code": code,
        "name": "Compressor",
        "category": "refrigeration",
        "acquired_on": "2024-01-15",
        "cost_cents": 120000,
        "salvage_cents": 12000,
        "useful_life_months": 12,
        "site_code": "NORTH",
    }
    defaults.update(kwargs)
    return assets.register_asset(conn, **defaults)  # type: ignore[arg-type]


def ticket(conn: sqlite3.Connection, **kwargs: object) -> dict[str, Any]:
    defaults: dict[str, object] = {
        "customer_code": "ACME",
        "subject": "Pallet count mismatch",
        "priority": "high",
        "opened_at": "2026-01-05T09:00:00Z",
    }
    defaults.update(kwargs)
    return servicedesk.create_ticket(conn, **defaults)  # type: ignore[arg-type]


# -- scheduling ----------------------------------------------------------


def test_assignment_end_hostile_falsy_not_open_ended(rconn: sqlite3.Connection) -> None:
    scheduling.create_pattern(rconn, code="D1", name="Days", days=[WORK])
    for hostile in (0, False, "", []):
        with pytest.raises(ValidationError):
            scheduling.assign_pattern(
                rconn,
                "W-01",
                "D1",
                starts_on="2027-01-04",
                ends_on=hostile,  # type: ignore[arg-type]
            )
    assert scheduling.list_assignments(rconn) == []


def test_calendar_edge_dates_do_not_overflow(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        scheduling.add_roster_entry(
            rconn,
            "W-01",
            work_date="9999-12-31",
            start_minute=1439,
            duration_minutes=2,
        )
    report = scheduling_reports.coverage_report(
        rconn, period_start="9999-12-31", period_end="9999-12-31"
    )
    assert report["row_count"] == 0
    scheduling.create_pattern(rconn, code="D1", name="Days", days=[WORK])
    assignment = scheduling.assign_pattern(rconn, "W-01", "D1", starts_on="9999-12-30")
    generated = scheduling.generate_roster(
        rconn,
        int(assignment["id"]),
        period_start="9999-12-31",
        period_end="9999-12-31",
    )
    assert generated["created_count"] == 1


def test_leave_minutes_cannot_exceed_the_range(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="minutes"):
        scheduling_requests.request_leave(
            rconn,
            "W-01",
            kind="sick",
            starts_on="2027-01-04",
            ends_on="2027-01-04",
            minutes=1441,
        )
    with pytest.raises(ValidationError, match="note"):
        scheduling_requests.adjust_leave_balance(rconn, "W-01", kind="sick", minutes=60)


def test_inactive_leave_policy_does_not_govern_enforcement(
    rconn: sqlite3.Connection,
) -> None:
    # An inactive policy is off: the kind default governs again.
    scheduling_requests.set_leave_policy(
        rconn, "W-01", kind="annual", enforce_balance=False, active=False
    )
    annual = scheduling_requests.request_leave(
        rconn,
        "W-01",
        kind="annual",
        starts_on="2027-01-04",
        ends_on="2027-01-04",
        minutes=60,
    )
    with pytest.raises(ConflictError, match="insufficient"):
        scheduling_requests.approve_leave(rconn, str(annual["number"]))
    scheduling_requests.set_leave_policy(
        rconn, "W-02", kind="sick", enforce_balance=True, active=False
    )
    sick = scheduling_requests.request_leave(
        rconn,
        "W-02",
        kind="sick",
        starts_on="2027-01-04",
        ends_on="2027-01-04",
        minutes=60,
    )
    assert scheduling_requests.approve_leave(rconn, str(sick["number"]))["status"] == "approved"


def test_approve_leave_for_departed_worker_refused(rconn: sqlite3.Connection) -> None:
    leave = scheduling_requests.request_leave(
        rconn,
        "W-01",
        kind="sick",
        starts_on="2027-01-04",
        ends_on="2027-01-04",
        minutes=60,
    )
    labour.set_worker_status(rconn, "W-01", "left")
    with pytest.raises(StateError, match="left"):
        scheduling_requests.approve_leave(rconn, str(leave["number"]))


def test_cancel_leave_cannot_restore_overlapping_entries(
    rconn: sqlite3.Connection,
) -> None:
    scheduling.create_pattern(
        rconn,
        code="N2",
        name="Night then day",
        days=[
            {"kind": "work", "start_minute": 1320, "duration_minutes": 720, "role": "picker"},
            {"kind": "work", "start_minute": 360, "duration_minutes": 600, "role": "picker"},
        ],
    )
    assignment = scheduling.assign_pattern(rconn, "W-01", "N2", starts_on="2027-01-04")
    leave = scheduling_requests.request_leave(
        rconn,
        "W-01",
        kind="sick",
        starts_on="2027-01-04",
        ends_on="2027-01-05",
        minutes=1000,
    )
    scheduling_requests.approve_leave(rconn, str(leave["number"]))
    generated = scheduling.generate_roster(
        rconn,
        int(assignment["id"]),
        period_start="2027-01-04",
        period_end="2027-01-05",
    )
    assert generated["on_leave"] == 2  # the two leave entries overlap each other
    with pytest.raises(ConflictError, match="overlap"):
        scheduling_requests.cancel_leave(rconn, str(leave["number"]))
    assert scheduling_requests.get_leave_request(rconn, str(leave["number"]))["status"] == (
        "approved"
    )
    assert len(scheduling.list_roster_entries(rconn, status="leave")) == 2


def test_approving_swap_supersedes_other_pending_swaps(
    rconn: sqlite3.Connection,
) -> None:
    first = entry(rconn, "W-01", "2027-02-01")
    second = entry(rconn, "W-02", "2027-02-02")
    third = entry(rconn, "W-03", "2027-02-03")
    swap_one = scheduling_requests.request_swap(rconn, int(first["id"]), int(second["id"]))
    swap_two = scheduling_requests.request_swap(rconn, int(first["id"]), int(third["id"]))
    scheduling_requests.approve_swap(rconn, str(swap_one["number"]))
    # The second request named W-01's entry; that entry is W-02's now,
    # so the request no longer describes the exchange it was filed for.
    stale = scheduling_requests.get_swap_request(rconn, str(swap_two["number"]))
    assert stale["status"] == "cancelled"
    with pytest.raises(StateError, match="cannot be decided"):
        scheduling_requests.approve_swap(rconn, str(swap_two["number"]))
    assert scheduling.get_roster_entry(rconn, int(first["id"]))["worker_code"] == "W-02"
    assert scheduling.get_roster_entry(rconn, int(third["id"]))["worker_code"] == "W-03"


def test_coverage_role_match_is_case_insensitive(rconn: sqlite3.Connection) -> None:
    scheduling.add_roster_entry(
        rconn,
        "W-01",
        work_date="2027-01-04",  # a Monday
        start_minute=360,
        duration_minutes=600,
        role="picker",
    )
    scheduling.add_roster_entry(
        rconn,
        "W-02",
        work_date="2027-01-04",
        start_minute=360,
        duration_minutes=600,
        role="Picker",
    )
    scheduling_reports.set_coverage_requirement(
        rconn, weekday="monday", start_minute=360, required_headcount=2, role="PICKER"
    )
    report = scheduling_reports.coverage_report(
        rconn, period_start="2027-01-04", period_end="2027-01-04"
    )
    assert report["rows"][0]["scheduled_headcount"] == 2
    assert report["total_shortfall"] == 0


def test_cli_clock_and_day_parsers_reject_hostile_text() -> None:
    with pytest.raises(ValidationError):
        parse_clock("0" * 5000 + ":00", field="start")
    with pytest.raises(ValidationError):
        parse_clock("06:000", field="start")
    with pytest.raises(ValidationError):
        _parse_day("work:06:00:600:30:picker:extra")
    with pytest.raises(ValidationError):
        _parse_day("work:06:00:٦٠٠")
    assert _parse_day("work:06:00:600:30:picker")["role"] == "picker"


# -- assets --------------------------------------------------------------


def test_dispose_before_a_revaluation_refused(rconn: sqlite3.Connection) -> None:
    asset(rconn)
    assets.revalue_asset(
        rconn,
        "COMP-01",
        revalued_on="2024-06-15",
        new_book_cents=90000,
        reason="insurance valuation",
    )
    with pytest.raises(ValidationError, match="revaluation"):
        assets.dispose_asset(rconn, "COMP-01", disposed_on="2024-03-01", kind="sale")
    with pytest.raises(ValidationError, match="revaluation"):
        assets.dispose_asset(rconn, "COMP-01", disposed_on="2024-06-10", kind="sale")
    disposed = assets.dispose_asset(
        rconn, "COMP-01", disposed_on="2024-06-15", kind="sale", proceeds_cents=95000
    )
    assert disposed["gain_loss_cents"] == 5000


def test_asset_hostile_falsy_inputs_not_silently_defaulted(
    rconn: sqlite3.Connection,
) -> None:
    asset(rconn)
    with pytest.raises(ValidationError):
        assets.get_asset(rconn, "COMP-01", as_of=0)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        assets.list_assets(rconn, as_of=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        assets_reports.book_value_report(rconn, as_of="")
    with pytest.raises(ValidationError):
        assets.transfer_asset(rconn, "COMP-01", site_code="")
    assert assets.get_asset(rconn, "COMP-01")["site_code"] == "NORTH"
    with pytest.raises(ValidationError):
        asset(rconn, "X-1", equipment_code=False)
    with pytest.raises(ValidationError):
        asset(rconn, "X-2", site_code=0)
    with pytest.raises(ValidationError):
        asset(rconn, "X-3", declining_rate_bp=False)


def test_journal_period_must_be_ascii(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="YYYY-MM"):
        assets_reports.depreciation_journal(
            rconn,
            period_from="٢٠٢٦-٠١",  # noqa: RUF001 - the attack itself
            period_to="٢٠٢٦-٠٢",
        )


def test_schedule_survives_a_long_fully_depreciated_gap(
    rconn: sqlite3.Connection,
) -> None:
    asset(rconn, acquired_on="1000-01-15", site_code=None)
    assets.revalue_asset(
        rconn,
        "COMP-01",
        revalued_on="2026-01-01",
        new_book_cents=60000,
        reason="heritage plant revalued",
        remaining_life_months=12,
    )
    schedule = assets_reports.depreciation_schedule(rconn, "COMP-01")
    assert schedule["rows"][-1]["period"] == "2026-12"
    assert schedule["final_book_value_cents"] == 12000
    assert schedule["total_charge_cents"] == 108000 + 48000


# -- service desk --------------------------------------------------------


def test_ticket_hostile_falsy_timestamps_not_now(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        ticket(rconn, opened_at=0)
    with pytest.raises(ValidationError):
        ticket(rconn, opened_at="")
    opened = ticket(rconn)
    number = str(opened["number"])
    with pytest.raises(ValidationError):
        servicedesk.add_message(rconn, number, body="hi", entry_at=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        servicedesk.resolve_ticket(rconn, number, resolved_at=0)  # type: ignore[arg-type]
    assert servicedesk.get_ticket(rconn, number)["status"] == "open"


def test_ticket_thread_and_resolution_are_chronological(
    rconn: sqlite3.Connection,
) -> None:
    number = str(ticket(rconn)["number"])
    servicedesk.add_message(
        rconn, number, body="Looking", kind="internal", entry_at="2026-01-05T10:00:00Z"
    )
    # A public reply backdated before the thread's last entry would
    # stamp a first response earlier than work already recorded.
    with pytest.raises(ValidationError, match="precede"):
        servicedesk.add_message(rconn, number, body="Hello", entry_at="2026-01-05T09:30:00Z")
    assert servicedesk.get_ticket(rconn, number)["first_response_at"] == ""
    servicedesk.add_message(rconn, number, body="Hello", entry_at="2026-01-05T10:30:00Z")
    with pytest.raises(ValidationError, match="precede"):
        servicedesk.resolve_ticket(rconn, number, resolved_at="2026-01-05T10:15:00Z")
    servicedesk.resolve_ticket(rconn, number, resolved_at="2026-01-05T12:00:00Z")
    with pytest.raises(ValidationError, match="precede"):
        servicedesk.add_message(
            rconn,
            number,
            body="Still broken",
            author_role="customer",
            entry_at="2026-01-05T11:00:00Z",
        )
    assert servicedesk.get_ticket(rconn, number)["status"] == "resolved"
    reopened = servicedesk.add_message(
        rconn,
        number,
        body="Still broken",
        author_role="customer",
        entry_at="2026-01-05T13:00:00Z",
    )
    assert reopened["status"] == "in_progress" or reopened["status"] == "open"


def test_stats_period_at_calendar_edge(rconn: sqlite3.Connection) -> None:
    stats = servicedesk_reports.servicedesk_stats(
        rconn, period_start="9999-12-01", period_end="9999-12-31"
    )
    assert stats["ticket_count"] == 0


def test_breach_report_as_of_ignores_future_stamps(rconn: sqlite3.Connection) -> None:
    late = str(ticket(rconn, subject="Late")["number"])
    servicedesk.add_message(rconn, late, body="On it", entry_at="2026-01-05T10:00:00Z")
    servicedesk.resolve_ticket(rconn, late, resolved_at="2026-01-05T19:00:00Z")
    slow = str(ticket(rconn, subject="Slow")["number"])
    servicedesk.add_message(rconn, slow, body="Sorry", entry_at="2026-01-05T15:00:00Z")
    # Judged at noon the slow ticket had not yet responded, even
    # though its eventual first response is on the record today.
    report = servicedesk_reports.sla_breach_report(rconn, as_of="2026-01-05T12:00:00Z")
    assert report["resolved_late_count"] == 1
    breaches = report["breaches"]  # type: ignore[assignment]
    assert [row["number"] for row in breaches] == [slow]  # type: ignore[union-attr]
    assert breaches[0]["response_breached"] is True  # type: ignore[index]
    assert breaches[0]["resolution_breached"] is False  # type: ignore[index]


# -- races already sound -------------------------------------------------


def _race(path: str, fn: object) -> list[str]:
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        conn = db_module.connect(path)
        try:
            barrier.wait(timeout=10)
            fn(conn)  # type: ignore[operator]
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


def _seed_workers(conn: sqlite3.Connection) -> None:
    for code in ("W-01", "W-02"):
        labour.create_worker(conn, code=code, name=f"Worker {code}", role="picker")


def test_double_swap_approve_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "swap.db")
    conn = db_module.connect(path)
    try:
        _seed_workers(conn)
        mine = entry(conn, "W-01", "2027-02-01")
        theirs = entry(conn, "W-02", "2027-02-02")
        swap = scheduling_requests.request_swap(conn, int(mine["id"]), int(theirs["id"]))
        number = str(swap["number"])
    finally:
        conn.close()
    results = _race(path, lambda c: scheduling_requests.approve_swap(c, number))
    assert results == ["StateError", "ok"]
    check = db_module.connect(path)
    try:
        assert scheduling.get_roster_entry(check, int(mine["id"]))["worker_code"] == "W-02"
    finally:
        check.close()


def test_double_accrual_race_credits_once(tmp_path: Path) -> None:
    path = str(tmp_path / "accrual.db")
    conn = db_module.connect(path)
    try:
        _seed_workers(conn)
        scheduling_requests.set_leave_policy(conn, "W-01", kind="annual", minutes_per_month=1000)
    finally:
        conn.close()
    results = _race(path, lambda c: scheduling_requests.run_leave_accrual(c, period="2027-01"))
    assert results == ["ok", "ok"]
    check = db_module.connect(path)
    try:
        assert scheduling_requests.leave_balance(check, "W-01")["balance_minutes"] == 1000
    finally:
        check.close()


def test_double_dispose_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "dispose.db")
    conn = db_module.connect(path)
    try:
        asset(conn, site_code=None)
    finally:
        conn.close()
    results = _race(
        path,
        lambda c: assets.dispose_asset(
            c, "COMP-01", disposed_on="2024-06-01", kind="sale", proceeds_cents=90000
        ),
    )
    assert results == ["StateError", "ok"]


def test_double_csat_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "csat.db")
    conn = db_module.connect(path)
    try:
        catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
        number = str(ticket(conn)["number"])
        servicedesk.resolve_ticket(conn, number, resolved_at="2026-01-05T12:00:00Z")
    finally:
        conn.close()
    results = _race(path, lambda c: servicedesk.record_csat(c, number, score=5))
    assert results == ["ConflictError", "ok"]
