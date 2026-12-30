"""Deep boundary tests for visitors: gates, badges, overstay grace."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import sites, visitors, visitors_reports
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.visitors_schema import apply_visitors_schema

ARRIVE = "2026-01-05T08:00:00Z"
DEPART = "2026-01-05T16:00:00Z"


@pytest.fixture()
def vconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_visitors_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    visitors.register_company(
        conn, code="COOLFIX", name="CoolFix Refrigeration", insurance_expiry="2026-12-31"
    )
    visitors.approve_company(conn, "COOLFIX")
    yield conn


def booked(conn: sqlite3.Connection, name: str = "Sam Reed", **kwargs: object) -> dict:
    defaults: dict[str, object] = {
        "visitor_name": name,
        "host": "jo",
        "purpose": "Compressor service",
        "company_code": "COOLFIX",
        "site_code": "NORTH",
        "expected_from": ARRIVE,
        "expected_until": DEPART,
    }
    defaults.update(kwargs)
    return visitors.pre_register(conn, **defaults)  # type: ignore[arg-type]


def check_in(conn: sqlite3.Connection, visit: dict, badge: str, at: str = ARRIVE) -> dict:
    return visitors.check_in(conn, str(visit["number"]), badge_number=badge, at=at, induction=True)


def test_overstay_grace_exact_boundary(vconn: sqlite3.Connection) -> None:
    visit = booked(vconn, expected_until="2026-01-05T10:00:00Z")
    check_in(vconn, visit, "B-1")
    # 30 minutes overdue with 30 grace: not yet an overstay.
    report = visitors_reports.overstay_report(vconn, as_of="2026-01-05T10:30:00Z", grace_minutes=30)
    assert report["overstay_count"] == 0
    # One minute later it is, and minutes_overdue is the raw figure,
    # not reduced by the grace.
    report = visitors_reports.overstay_report(vconn, as_of="2026-01-05T10:31:00Z", grace_minutes=30)
    assert report["overstay_count"] == 1
    assert report["overstays"][0]["minutes_overdue"] == 31


def test_overstay_seconds_floor_to_whole_minutes(vconn: sqlite3.Connection) -> None:
    visit = booked(vconn, expected_until="2026-01-05T10:00:00Z")
    check_in(vconn, visit, "B-1")
    # 59 seconds past departure floors to zero whole minutes overdue.
    report = visitors_reports.overstay_report(vconn, as_of="2026-01-05T10:00:59Z")
    assert report["overstay_count"] == 0
    report = visitors_reports.overstay_report(vconn, as_of="2026-01-05T10:01:00Z")
    assert report["overstays"][0]["minutes_overdue"] == 1


def test_overstay_grace_bounds(vconn: sqlite3.Connection) -> None:
    report = visitors_reports.overstay_report(vconn, as_of=ARRIVE, grace_minutes=1440)
    assert report["grace_minutes"] == 1440
    for bad in (-1, 1441, True):
        with pytest.raises(ValidationError):
            visitors_reports.overstay_report(
                vconn,
                as_of=ARRIVE,
                grace_minutes=bad,  # type: ignore[arg-type]
            )


def test_on_site_as_of_before_check_in_clamps_to_zero(vconn: sqlite3.Connection) -> None:
    visit = booked(vconn)
    check_in(vconn, visit, "B-1", at="2026-01-05T09:00:00Z")
    # Replay honesty: before the check-in instant the visitor was
    # not on site yet, whatever the current status says.
    board = visitors_reports.on_site_report(vconn, as_of="2026-01-05T08:30:00Z")
    assert board["on_site_count"] == 0
    assert board["visits"] == []
    board = visitors_reports.on_site_report(vconn, as_of="2026-01-05T09:00:00Z")
    assert board["on_site_count"] == 1
    assert board["visits"][0]["minutes_on_site"] == 0


def test_compliance_horizon_and_expiry_day_edges(vconn: sqlite3.Connection) -> None:
    visitors.register_company(vconn, code="EDGECO", name="Edge Co", insurance_expiry="2026-02-04")
    visitors.approve_company(vconn, "EDGECO")
    visitors.register_company(vconn, code="FARCO", name="Far Co", insurance_expiry="2026-02-05")
    visitors.approve_company(vconn, "FARCO")
    report = visitors_reports.compliance_report(vconn, as_of="2026-01-05", expiring_within_days=30)
    by_code = {c["code"]: c for c in report["companies"]}
    # Expiry exactly on the horizon warns; one day beyond does not.
    assert by_code["EDGECO"]["warnings"]
    assert by_code["EDGECO"]["insurance_days_left"] == 30
    assert by_code["FARCO"]["warnings"] == []
    # On the expiry day itself the company may still check in.
    on_day = visitors_reports.compliance_report(vconn, as_of="2026-02-04")
    edge = next(c for c in on_day["companies"] if c["code"] == "EDGECO")
    assert edge["can_check_in"] is True
    assert edge["insurance_days_left"] == 0
    day_after = visitors_reports.compliance_report(vconn, as_of="2026-02-05")
    edge = next(c for c in day_after["companies"] if c["code"] == "EDGECO")
    assert edge["can_check_in"] is False
    assert edge["insurance_days_left"] == -1


def test_supplier_with_expired_recorded_insurance_blocked(
    vconn: sqlite3.Connection,
) -> None:
    # Suppliers need no insurance, but a recorded expired policy
    # still blocks: the paper on file says cover lapsed.
    visitors.register_company(
        vconn, code="SUPCO", name="Supply Co", kind="supplier", insurance_expiry="2026-01-04"
    )
    visitors.approve_company(vconn, "SUPCO")
    visit = booked(vconn, company_code="SUPCO", name="Dee Moss")
    with pytest.raises(StateError, match="insurance expired"):
        check_in(vconn, visit, "B-1")
    report = visitors_reports.compliance_report(vconn, as_of="2026-01-05")
    sup = next(c for c in report["companies"] if c["code"] == "SUPCO")
    assert sup["can_check_in"] is False


def test_badge_trimmed_and_case_folded(vconn: sqlite3.Connection) -> None:
    first = booked(vconn)
    checked = check_in(vconn, first, "  B-1  ")
    assert checked["badge_number"] == "B-1"
    second = booked(vconn, name="Pat Lee")
    # Badges canonicalise to upper case, so a differently-cased
    # spelling is the same badge in the pool, not a second one.
    with pytest.raises(ConflictError, match="already held"):
        check_in(vconn, second, "b-1")
    third = booked(vconn, name="Kim Fox")
    with pytest.raises(ConflictError, match="already held"):
        check_in(vconn, third, " B-1")


def test_check_in_at_and_after_expected_departure(vconn: sqlite3.Connection) -> None:
    # The expected window is a plan, not a gate: late arrivals are
    # admitted and immediately show as overstays.
    visit = booked(vconn)
    checked = check_in(vconn, visit, "B-1", at=DEPART)
    assert checked["status"] == "checked_in"
    late = booked(vconn, name="Pat Lee")
    checked = check_in(vconn, late, "B-2", at="2026-01-05T17:00:00Z")
    assert checked["status"] == "checked_in"
    report = visitors_reports.overstay_report(vconn, as_of="2026-01-05T18:00:00Z")
    assert [o["visitor_name"] for o in report["overstays"]] == ["Sam Reed", "Pat Lee"]
    assert [o["minutes_overdue"] for o in report["overstays"]] == [120, 120]


def test_history_limit_and_period_cap(vconn: sqlite3.Connection) -> None:
    for index in range(5):
        booked(vconn, name=f"Visitor {index}")
    limited = visitors_reports.visit_history(
        vconn, period_start="2026-01-05", period_end="2026-01-05", limit=2
    )
    # The limit pages the list; counts judge the whole period so a
    # truncated page cannot understate the outcomes.
    assert len(limited["visits"]) == 2
    assert limited["visit_count"] == 5
    assert limited["counts_by_status"]["expected"] == 5
    # A leap year fits the 366-day cap exactly; one more day refuses.
    year = visitors_reports.visit_history(vconn, period_start="2024-01-01", period_end="2024-12-31")
    assert year["visit_count"] == 0
    with pytest.raises(ValidationError, match="longer than"):
        visitors_reports.visit_history(vconn, period_start="2024-01-01", period_end="2025-01-01")


def test_history_membership_by_expected_arrival(vconn: sqlite3.Connection) -> None:
    visit = booked(
        vconn,
        expected_from="2026-01-05T23:30:00Z",
        expected_until="2026-01-06T02:00:00Z",
    )
    check_in(vconn, visit, "B-1", at="2026-01-05T23:45:00Z")
    visitors.check_out(vconn, str(visit["number"]), at="2026-01-06T01:00:00Z")
    monday = visitors_reports.visit_history(
        vconn, period_start="2026-01-05", period_end="2026-01-05"
    )
    assert monday["visit_count"] == 1
    assert monday["visits"][0]["minutes_on_site"] == 75
    tuesday = visitors_reports.visit_history(
        vconn, period_start="2026-01-06", period_end="2026-01-06"
    )
    assert tuesday["visit_count"] == 0


def test_seeded_on_site_and_overstay_model(vconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    on_site: dict[str, tuple[int, int]] = {}  # name -> (in minute, until minute)
    for index in range(20):
        name = f"Visitor {index:02d}"
        in_minute = rng.randrange(0, 240)
        until_minute = in_minute + rng.randrange(30, 480)
        visit = booked(
            vconn,
            name=name,
            expected_from=ARRIVE,
            expected_until=f"2026-01-05T{8 + until_minute // 60:02d}:{until_minute % 60:02d}:00Z",
        )
        check_in(
            vconn,
            visit,
            f"B-{index}",
            at=f"2026-01-05T{8 + in_minute // 60:02d}:{in_minute % 60:02d}:00Z",
        )
        if rng.random() < 0.4:
            visitors.check_out(
                vconn,
                str(visit["number"]),
                at=f"2026-01-05T{8 + (in_minute + 10) // 60:02d}:{(in_minute + 10) % 60:02d}:00Z",
            )
        else:
            on_site[name] = (in_minute, until_minute)
    as_of_minute = 360  # 14:00
    board = visitors_reports.on_site_report(vconn, as_of="2026-01-05T14:00:00Z")
    assert board["on_site_count"] == len(on_site)
    for entry in board["visits"]:
        in_minute, _ = on_site[str(entry["visitor_name"])]
        assert entry["minutes_on_site"] == max(0, as_of_minute - in_minute)
    # Longest on site first.
    minutes = [entry["minutes_on_site"] for entry in board["visits"]]
    assert minutes == sorted(minutes, reverse=True)
    for grace in (0, 15, 60):
        report = visitors_reports.overstay_report(
            vconn, as_of="2026-01-05T14:00:00Z", grace_minutes=grace
        )
        expected = {
            name: as_of_minute - until
            for name, (_, until) in on_site.items()
            if as_of_minute - until > grace
        }
        assert {o["visitor_name"]: o["minutes_overdue"] for o in report["overstays"]} == expected
