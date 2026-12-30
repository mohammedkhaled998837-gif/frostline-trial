"""Service tests for visitor and contractor management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import sites, visitors, visitors_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.visitors_schema import apply_visitors_schema

DAY = "2026-01-05"
ARRIVE = "2026-01-05T08:00:00Z"
DEPART = "2026-01-05T16:00:00Z"


@pytest.fixture()
def vconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_visitors_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    yield conn


def approved_contractor(
    conn: sqlite3.Connection, code: str = "COOLFIX", expiry: str | None = "2026-12-31"
) -> dict[str, object]:
    visitors.register_company(
        conn, code=code, name="CoolFix Refrigeration", insurance_expiry=expiry
    )
    return visitors.approve_company(conn, code)


def booked_visit(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "visitor_name": "Sam Reed",
        "host": "jo",
        "purpose": "Compressor service",
        "company_code": "COOLFIX",
        "site_code": "NORTH",
        "expected_from": ARRIVE,
        "expected_until": DEPART,
    }
    defaults.update(kwargs)
    return visitors.pre_register(conn, **defaults)  # type: ignore[arg-type]


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE visits")
    conn.execute("DROP TABLE visitor_companies")
    with pytest.raises(DatabaseError, match="visitor tables are missing"):
        visitors.register_company(conn, code="COOLFIX", name="CoolFix")
    apply_visitors_schema(conn)
    apply_visitors_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE visits")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_visitors_schema(conn)


def test_company_lifecycle(vconn: sqlite3.Connection) -> None:
    company = visitors.register_company(
        vconn,
        code="coolfix",
        name="CoolFix Refrigeration",
        insurance_expiry="2026-03-31",
        insurance_reference="POL-881",
        contact_email="ops@coolfix.example",
    )
    assert company["code"] == "COOLFIX"
    assert company["status"] == "pending"
    assert company["approved_at"] == ""
    with pytest.raises(ConflictError, match="already exists"):
        visitors.register_company(vconn, code="COOLFIX", name="Again")
    with pytest.raises(ValidationError, match="company kind"):
        visitors.register_company(vconn, code="X1", name="X", kind="alien")
    with pytest.raises(NotFoundError):
        visitors.get_company(vconn, "NOPE")

    approved = visitors.approve_company(vconn, "COOLFIX")
    assert approved["status"] == "approved"
    assert approved["approved_at"] != ""
    assert visitors.approve_company(vconn, "COOLFIX")["approved_at"] == approved["approved_at"]

    suspended = visitors.suspend_company(vconn, "COOLFIX")
    assert suspended["status"] == "suspended"
    renewed = visitors.renew_insurance(
        vconn, "COOLFIX", insurance_expiry="2027-03-31", insurance_reference="POL-902"
    )
    assert renewed["insurance_expiry"] == "2027-03-31"
    assert renewed["insurance_reference"] == "POL-902"
    assert [c["code"] for c in visitors.list_companies(vconn, status="suspended")] == ["COOLFIX"]
    assert visitors.list_companies(vconn, search="cool")[0]["code"] == "COOLFIX"


def test_check_in_happy_path_and_badge_reuse(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    visit = booked_visit(vconn)
    assert visit["number"].startswith("VIS-")  # type: ignore[union-attr]
    assert visit["status"] == "expected"
    assert visit["company_code"] == "COOLFIX"
    assert visit["site_code"] == "NORTH"

    with pytest.raises(StateError, match="induction"):
        visitors.check_in(vconn, str(visit["number"]), badge_number="B-12", at=ARRIVE)
    acked = visitors.acknowledge_induction(vconn, str(visit["number"]), at=ARRIVE)
    assert acked["induction_ack_at"] == ARRIVE
    # Idempotent: the first acknowledgement stands.
    again = visitors.acknowledge_induction(vconn, str(visit["number"]), at="2026-01-05T08:05:00Z")
    assert again["induction_ack_at"] == ARRIVE

    checked = visitors.check_in(
        vconn, str(visit["number"]), badge_number="B-12", at="2026-01-05T08:10:00Z"
    )
    assert checked["status"] == "checked_in"
    assert checked["badge_number"] == "B-12"
    with pytest.raises(StateError, match="only an expected visit"):
        visitors.check_in(vconn, str(visit["number"]), badge_number="B-13", at=ARRIVE)

    out = visitors.check_out(vconn, str(visit["number"]), at="2026-01-05T15:00:00Z")
    assert out["status"] == "checked_out"
    assert out["badge_number"] == "B-12"  # kept for history

    # The badge is free again for the next visitor.
    second = booked_visit(vconn, visitor_name="Pat Lee")
    reused = visitors.check_in(
        vconn, str(second["number"]), badge_number="B-12", at=ARRIVE, induction=True
    )
    assert reused["status"] == "checked_in"
    assert reused["induction_ack_at"] == ARRIVE


def test_badge_and_person_conflicts(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    first = booked_visit(vconn)
    visitors.check_in(vconn, str(first["number"]), badge_number="B-1", at=ARRIVE, induction=True)
    other = booked_visit(vconn, visitor_name="Pat Lee")
    with pytest.raises(ConflictError, match="badge B-1 is already held"):
        visitors.check_in(
            vconn, str(other["number"]), badge_number="B-1", at=ARRIVE, induction=True
        )
    same_person = booked_visit(vconn)
    with pytest.raises(ConflictError, match="already on site"):
        visitors.check_in(
            vconn, str(same_person["number"]), badge_number="B-2", at=ARRIVE, induction=True
        )


def test_company_gate_at_check_in(vconn: sqlite3.Connection) -> None:
    # Pending company: refused until approved.
    visitors.register_company(
        vconn, code="PENDCO", name="Pending Co", insurance_expiry="2026-12-31"
    )
    visit = booked_visit(vconn, company_code="PENDCO")
    with pytest.raises(StateError, match="pending"):
        visitors.check_in(
            vconn, str(visit["number"]), badge_number="B-1", at=ARRIVE, induction=True
        )
    visitors.approve_company(vconn, "PENDCO")
    visitors.check_in(vconn, str(visit["number"]), badge_number="B-1", at=ARRIVE, induction=True)
    visitors.check_out(vconn, str(visit["number"]), at="2026-01-05T09:00:00Z")

    # Suspended company: refused.
    visitors.suspend_company(vconn, "PENDCO")
    second = booked_visit(vconn, company_code="PENDCO", visitor_name="Pat Lee")
    with pytest.raises(StateError, match="suspended"):
        visitors.check_in(
            vconn, str(second["number"]), badge_number="B-2", at=ARRIVE, induction=True
        )

    # Expired insurance: refused on the day after expiry, fine on it.
    approved_contractor(vconn, code="OLDCO", expiry="2026-01-04")
    expired = booked_visit(vconn, company_code="OLDCO", visitor_name="Kim Fox")
    with pytest.raises(StateError, match="insurance expired on 2026-01-04"):
        visitors.check_in(
            vconn, str(expired["number"]), badge_number="B-3", at=ARRIVE, induction=True
        )
    visitors.renew_insurance(vconn, "OLDCO", insurance_expiry="2026-01-05")
    visitors.check_in(vconn, str(expired["number"]), badge_number="B-3", at=ARRIVE, induction=True)

    # Contractor with no insurance on file: refused.
    approved_contractor(vconn, code="NOINS", expiry=None)
    bare = booked_visit(vconn, company_code="NOINS", visitor_name="Al Ray")
    with pytest.raises(StateError, match="no insurance on file"):
        visitors.check_in(vconn, str(bare["number"]), badge_number="B-4", at=ARRIVE, induction=True)

    # A supplier needs approval but not insurance.
    visitors.register_company(vconn, code="SUPCO", name="Supply Co", kind="supplier")
    visitors.approve_company(vconn, "SUPCO")
    supplier = booked_visit(vconn, company_code="SUPCO", visitor_name="Dee Moss")
    checked = visitors.check_in(
        vconn, str(supplier["number"]), badge_number="B-5", at=ARRIVE, induction=True
    )
    assert checked["status"] == "checked_in"


def test_walk_in_and_refused_walk_in_leaves_nothing(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    visit = visitors.walk_in(
        vconn,
        visitor_name="Sam Reed",
        host="jo",
        purpose="Emergency callout",
        badge_number="B-9",
        company_code="COOLFIX",
        site_code="NORTH",
        at=ARRIVE,
        induction=True,
    )
    assert visit["status"] == "checked_in"
    assert visit["expected_from"] == ARRIVE
    assert visit["expected_until"] == "2026-01-05T20:00:00Z"

    visitors.suspend_company(vconn, "COOLFIX")
    with pytest.raises(StateError, match="suspended"):
        visitors.walk_in(
            vconn,
            visitor_name="Pat Lee",
            host="jo",
            purpose="Callout",
            badge_number="B-10",
            company_code="COOLFIX",
            at=ARRIVE,
            induction=True,
        )
    assert [v["visitor_name"] for v in visitors.list_visits(vconn)] == ["Sam Reed"]


def test_cancel_no_show_and_window_validation(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    visit = booked_visit(vconn)
    cancelled = visitors.cancel_visit(vconn, str(visit["number"]), reason="Job postponed")
    assert cancelled["status"] == "cancelled"
    assert visitors.cancel_visit(vconn, str(visit["number"]))["status"] == "cancelled"
    with pytest.raises(StateError, match="only an expected visit can check in"):
        visitors.check_in(
            vconn, str(visit["number"]), badge_number="B-1", at=ARRIVE, induction=True
        )

    second = booked_visit(vconn, visitor_name="Pat Lee")
    assert visitors.mark_no_show(vconn, str(second["number"]))["status"] == "no_show"

    with pytest.raises(ValidationError, match="must be after expected from"):
        booked_visit(vconn, expected_until=ARRIVE)
    with pytest.raises(NotFoundError):
        booked_visit(vconn, site_code="SOUTH")
    with pytest.raises(NotFoundError):
        booked_visit(vconn, company_code="GHOST")
    with pytest.raises(ValidationError, match="escort"):
        booked_visit(vconn, escort_required="yes")
    with pytest.raises(ValidationError, match="checked in at"):
        visitors.check_in(vconn, "VIS-2026-9999", badge_number="B-1", at="not-a-time")


def test_check_out_guards(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    visit = booked_visit(vconn)
    with pytest.raises(StateError, match="only a checked-in visit"):
        visitors.check_out(vconn, str(visit["number"]), at=ARRIVE)
    visitors.check_in(vconn, str(visit["number"]), badge_number="B-1", at=ARRIVE, induction=True)
    with pytest.raises(ValidationError, match="before check-in"):
        visitors.check_out(vconn, str(visit["number"]), at="2026-01-05T07:00:00Z")


def test_reports_on_site_overstay_history(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn)
    early = booked_visit(vconn, expected_until="2026-01-05T10:00:00Z")
    visitors.check_in(vconn, str(early["number"]), badge_number="B-1", at=ARRIVE, induction=True)
    late = booked_visit(vconn, visitor_name="Pat Lee")
    visitors.check_in(
        vconn, str(late["number"]), badge_number="B-2", at="2026-01-05T09:00:00Z", induction=True
    )
    gone = booked_visit(vconn, visitor_name="Kim Fox")
    visitors.check_in(vconn, str(gone["number"]), badge_number="B-3", at=ARRIVE, induction=True)
    visitors.check_out(vconn, str(gone["number"]), at="2026-01-05T09:30:00Z")
    booked_visit(vconn, visitor_name="Al Ray")  # still expected

    board = visitors_reports.on_site_report(vconn, as_of="2026-01-05T11:00:00Z")
    assert board["on_site_count"] == 2
    assert [v["visitor_name"] for v in board["visits"]] == ["Sam Reed", "Pat Lee"]
    assert board["visits"][0]["minutes_on_site"] == 180
    assert visitors_reports.on_site_report(vconn, site_code="NORTH")["on_site_count"] == 2

    # Exactly at expected departure is not an overstay yet.
    assert (
        visitors_reports.overstay_report(vconn, as_of="2026-01-05T10:00:00Z")["overstay_count"] == 0
    )
    overstays = visitors_reports.overstay_report(vconn, as_of="2026-01-05T11:00:00Z")
    assert overstays["overstay_count"] == 1
    assert overstays["overstays"][0]["minutes_overdue"] == 60
    assert (
        visitors_reports.overstay_report(vconn, as_of="2026-01-05T11:00:00Z", grace_minutes=60)[
            "overstay_count"
        ]
        == 0
    )

    history = visitors_reports.visit_history(
        vconn, period_start=DAY, period_end=DAY, company_code="COOLFIX"
    )
    assert history["visit_count"] == 4
    assert history["counts_by_status"] == {
        "expected": 1,
        "checked_in": 2,
        "checked_out": 1,
        "cancelled": 0,
        "no_show": 0,
    }
    kim = next(v for v in history["visits"] if v["visitor_name"] == "Kim Fox")
    assert kim["minutes_on_site"] == 90
    with pytest.raises(ValidationError, match="longer than"):
        visitors_reports.visit_history(vconn, period_start="2025-01-01", period_end="2026-12-31")


def test_compliance_report(vconn: sqlite3.Connection) -> None:
    approved_contractor(vconn, code="GOODCO", expiry="2027-06-30")
    approved_contractor(vconn, code="SOONCO", expiry="2026-01-20")
    approved_contractor(vconn, code="OLDCO", expiry="2025-12-31")
    visitors.register_company(vconn, code="PENDCO", name="Pending", insurance_expiry="2027-01-01")
    approved_contractor(vconn, code="NOINS", expiry=None)

    report = visitors_reports.compliance_report(vconn, as_of=DAY, expiring_within_days=30)
    assert report["company_count"] == 5
    assert report["blocked_count"] == 3
    assert report["expiring_count"] == 1
    by_code = {c["code"]: c for c in report["companies"]}
    assert by_code["GOODCO"]["can_check_in"] is True
    assert by_code["SOONCO"]["can_check_in"] is True
    assert by_code["SOONCO"]["insurance_days_left"] == 15
    assert by_code["SOONCO"]["warnings"]
    assert by_code["OLDCO"]["can_check_in"] is False
    assert by_code["OLDCO"]["insurance_days_left"] == -5
    assert by_code["PENDCO"]["blocked_reasons"]
    assert by_code["NOINS"]["blocked_reasons"] == ["no insurance on file"]
    # Blocked companies sort before compliant ones.
    assert report["companies"][0]["can_check_in"] is False
    assert report["companies"][-1]["can_check_in"] is True
