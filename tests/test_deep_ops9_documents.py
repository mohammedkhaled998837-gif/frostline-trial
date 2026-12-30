"""Deep boundary tests for the document register (round 17).

Retention derivation across leap years, review-window edges,
acknowledgement compliance floors, and report partitioning.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date

import pytest

from frostline import documents, documents_reports, labour, sites
from frostline.documents_common import add_months, add_years
from frostline.documents_schema import apply_documents_schema
from frostline.errors import StateError, ValidationError


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_documents_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    for index in range(1, 7):
        labour.create_worker(conn, code=f"W-{100 + index}", name=f"Worker {index}", role="picker")
    yield conn


def approved(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "title": "Chamber defrost procedure",
        "category": "PROCEDURE",
        "owner": "qa.lead",
        "site_code": "NORTH",
    }
    effective = str(defaults.pop("effective_date", "2026-01-15"))
    if "effective_date" in kwargs:
        effective = str(kwargs.pop("effective_date"))
    defaults.update(kwargs)
    created = documents.create_document(conn, **defaults)  # type: ignore[arg-type]
    documents.submit_for_review(conn, str(created["number"]))
    return documents.approve_document(
        conn,
        str(created["number"]),
        approved_by="ops.manager",
        effective_date=effective,
    )


def obsolete(conn: sqlite3.Connection, *, on_date: str, **kwargs: object) -> dict[str, object]:
    doc = approved(conn, **kwargs)
    return documents.make_obsolete(conn, str(doc["number"]), reason="Superseded", on_date=on_date)


# -- calendar arithmetic ------------------------------------------------


@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        (date(2026, 1, 31), 1, date(2026, 2, 28)),  # clamps, non-leap
        (date(2024, 1, 31), 1, date(2024, 2, 29)),  # clamps, leap
        (date(2026, 10, 31), 4, date(2027, 2, 28)),  # over year end
        (date(2026, 3, 31), 1, date(2026, 4, 30)),
        (date(2026, 12, 15), 1, date(2027, 1, 15)),  # plain year roll
        (date(2026, 1, 15), 120, date(2036, 1, 15)),  # maximum interval
        (date(2024, 2, 29), 12, date(2025, 2, 28)),
        (date(2024, 2, 29), 48, date(2028, 2, 29)),  # leap again
    ],
)
def test_add_months_clamping(start: date, months: int, expected: date) -> None:
    assert add_months(start, months) == expected


@pytest.mark.parametrize(
    ("start", "years", "expected"),
    [
        (date(2020, 2, 29), 1, date(2021, 2, 28)),
        (date(2020, 2, 29), 4, date(2024, 2, 29)),
        (date(2000, 2, 29), 100, date(2100, 2, 28)),  # 2100 is not a leap year
        (date(2026, 6, 30), 7, date(2033, 6, 30)),
    ],
)
def test_add_years_leap_edges(start: date, years: int, expected: date) -> None:
    assert add_years(start, years) == expected


def test_approve_at_calendar_edge_is_typed(dconn: sqlite3.Connection) -> None:
    created = documents.create_document(
        dconn, title="Far future form", category="FORM", owner="qa.lead"
    )
    documents.submit_for_review(dconn, str(created["number"]))
    with pytest.raises(ValidationError):
        documents.approve_document(
            dconn,
            str(created["number"]),
            approved_by="ops.manager",
            effective_date="9999-06-15",
        )
    # The failed approval leaves the document in review, not half-approved.
    assert documents.get_document(dconn, str(created["number"]))["status"] == "in_review"


def test_review_interval_bounds(dconn: sqlite3.Connection) -> None:
    for bad in (0, 121, True, "12"):
        with pytest.raises(ValidationError, match="review interval"):
            documents.create_document(
                dconn,
                title="Form",
                category="FORM",
                owner="qa.lead",
                review_interval_months=bad,  # type: ignore[arg-type]
            )
    monthly = approved(dconn, review_interval_months=1, effective_date="2026-01-31")
    assert monthly["review_due_date"] == "2026-02-28"
    decennial = approved(
        dconn, title="Decennial", review_interval_months=120, effective_date="2026-01-31"
    )
    assert decennial["review_due_date"] == "2036-01-31"


# -- retention derivation ------------------------------------------------


def test_retention_years_bounds(dconn: sqlite3.Connection) -> None:
    for bad in (0, 101, True):
        with pytest.raises(ValidationError, match="retention years"):
            documents.set_retention_policy(
                dconn,
                category="FORM",
                retention_years=bad,  # type: ignore[arg-type]
            )
    policy = documents.set_retention_policy(dconn, category="FORM", retention_years=100)
    assert policy["retention_years"] == 100
    policy = documents.set_retention_policy(dconn, category="FORM", retention_years=1)
    assert policy["retention_years"] == 1


def test_policy_change_rejudges_obsolete_documents(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=10)
    doc = obsolete(dconn, on_date="2020-02-29")
    assert doc["disposition_due_date"] == "2030-02-28"
    # Tightening the policy pulls the due date in for existing paper.
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=4)
    refreshed = documents.get_document(dconn, str(doc["number"]))
    assert refreshed["disposition_due_date"] == "2024-02-29"
    report = documents_reports.disposition_due_report(dconn, as_of="2024-02-29")
    assert report["due_count"] == 1
    assert report["due"][0]["days_overdue"] == 0
    # Loosening it again pushes the same document back out of due.
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=10)
    report = documents_reports.disposition_due_report(dconn, as_of="2024-02-29")
    assert report["due_count"] == 0
    assert report["not_yet_due_count"] == 1


def test_disposition_on_due_date_and_day_before(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=2)
    doc = obsolete(dconn, on_date="2024-06-01")
    with pytest.raises(StateError, match="retained until 2026-06-01"):
        documents.dispose_document(
            dconn,
            str(doc["number"]),
            method="destroy",
            disposed_by="qa.lead",
            on_date="2026-05-31",
        )
    disposed = documents.dispose_document(
        dconn,
        str(doc["number"]),
        method="destroy",
        disposed_by="qa.lead",
        on_date="2026-06-01",
    )
    assert disposed["disposed_date"] == "2026-06-01"
    # Disposed paper leaves the disposition report entirely.
    report = documents_reports.disposition_due_report(dconn, as_of="2026-06-02")
    assert report["due_count"] == 0
    assert report["not_yet_due_count"] == 0


def test_disposition_report_partitions_every_obsolete_document(
    dconn: sqlite3.Connection,
) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=1)
    due = obsolete(dconn, on_date="2024-01-01", title="Due")
    held = obsolete(dconn, on_date="2024-01-01", title="Held")
    documents.place_legal_hold(dconn, str(held["number"]), reason="Claim 9")
    no_policy = obsolete(dconn, on_date="2024-01-01", title="No policy", category="CERT")
    held_no_policy = obsolete(dconn, on_date="2024-01-01", title="Held, no policy", category="CERT")
    documents.place_legal_hold(dconn, str(held_no_policy["number"]), reason="Claim 10")
    not_yet = obsolete(dconn, on_date="2025-06-01", title="Not yet")
    approved(dconn, title="Still approved")
    report = documents_reports.disposition_due_report(dconn, as_of="2026-01-01")
    # Legal hold outranks the missing policy: both held rows sit there.
    assert [e["number"] for e in report["due"]] == [due["number"]]
    assert {e["number"] for e in report["on_hold"]} == {
        held["number"],
        held_no_policy["number"],
    }
    assert [e["number"] for e in report["no_policy"]] == [no_policy["number"]]
    assert report["not_yet_due_count"] == 1
    total = (
        report["due_count"]
        + report["on_hold_count"]
        + report["no_policy_count"]
        + report["not_yet_due_count"]
    )
    assert total == 5  # every obsolete document, exactly once
    assert not_yet["number"] not in {e["number"] for e in report["due"]}


def test_disposition_within_days_looks_ahead(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=1)
    doc = obsolete(dconn, on_date="2025-01-10")  # due 2026-01-10
    report = documents_reports.disposition_due_report(dconn, as_of="2026-01-01", within_days=9)
    assert report["due_count"] == 1
    assert report["due"][0]["days_overdue"] == -9
    short = documents_reports.disposition_due_report(dconn, as_of="2026-01-01", within_days=8)
    assert short["due_count"] == 0
    assert short["not_yet_due_count"] == 1
    assert doc["number"]


# -- review-due window ---------------------------------------------------


def test_review_due_window_edges(dconn: sqlite3.Connection) -> None:
    doc = approved(dconn, effective_date="2026-01-15")  # review due 2027-01-15
    # Due exactly at the horizon is included; one day short is not.
    inside = documents_reports.review_due_report(dconn, as_of="2026-12-16", within_days=30)
    assert [e["number"] for e in inside["documents"]] == [doc["number"]]
    assert inside["documents"][0]["days_until_due"] == 30
    assert inside["documents"][0]["overdue"] is False
    outside = documents_reports.review_due_report(dconn, as_of="2026-12-15", within_days=30)
    assert outside["documents"] == []
    # Due today is not overdue; due yesterday is, by one day.
    today = documents_reports.review_due_report(dconn, as_of="2027-01-15", within_days=0)
    assert today["overdue_count"] == 0
    assert today["documents"][0]["days_until_due"] == 0
    tomorrow = documents_reports.review_due_report(dconn, as_of="2027-01-16", within_days=0)
    assert tomorrow["overdue_count"] == 1
    assert tomorrow["documents"][0]["days_until_due"] == -1
    for bad in (-1, 3651, True):
        with pytest.raises(ValidationError, match="within days"):
            documents_reports.review_due_report(dconn, within_days=bad)  # type: ignore[arg-type]


def test_review_due_ignores_non_approved_and_sorts_by_due(
    dconn: sqlite3.Connection,
) -> None:
    late = approved(dconn, title="Late", effective_date="2025-01-15")
    soon = approved(dconn, title="Soon", effective_date="2025-06-15")
    draft = documents.create_document(dconn, title="Draft", category="FORM", owner="qa.lead")
    gone = obsolete(dconn, on_date="2025-01-01", title="Gone")
    report = documents_reports.review_due_report(dconn, as_of="2026-07-01", within_days=0)
    assert [e["number"] for e in report["documents"]] == [late["number"], soon["number"]]
    assert report["overdue_count"] == 2
    numbers = {e["number"] for e in report["documents"]}
    assert draft["number"] not in numbers
    assert gone["number"] not in numbers


# -- acknowledgement compliance ------------------------------------------


@pytest.mark.parametrize(
    ("acknowledged", "required", "expected_bp"),
    [(0, 3, 0), (1, 3, 3333), (2, 3, 6666), (3, 3, 10000), (1, 6, 1666), (5, 6, 8333)],
)
def test_acknowledgement_bp_floors(
    dconn: sqlite3.Connection, acknowledged: int, required: int, expected_bp: int
) -> None:
    doc = approved(dconn)
    codes = [f"W-{101 + index}" for index in range(required)]
    documents.require_acknowledgements(dconn, str(doc["number"]), worker_codes=codes)
    for code in codes[:acknowledged]:
        documents.acknowledge(dconn, str(doc["number"]), worker_code=code)
    report = documents_reports.acknowledgement_report(dconn)
    assert report["compliance_bp"] == expected_bp
    assert report["documents"][0]["compliance_bp"] == expected_bp
    assert report["total_required"] == required
    assert report["total_acknowledged"] == acknowledged


def test_acknowledgement_totals_span_documents(dconn: sqlite3.Connection) -> None:
    first = approved(dconn, title="First")
    second = approved(dconn, title="Second")
    documents.require_acknowledgements(dconn, str(first["number"]), worker_codes=["W-101", "W-102"])
    documents.require_acknowledgements(
        dconn, str(second["number"]), worker_codes=["W-101", "W-102", "W-103"]
    )
    documents.acknowledge(dconn, str(first["number"]), worker_code="W-101")
    documents.acknowledge(dconn, str(first["number"]), worker_code="W-102")
    documents.acknowledge(dconn, str(second["number"]), worker_code="W-101")
    report = documents_reports.acknowledgement_report(dconn)
    # 3 of 5 overall floors to 6000, not the average of the two rates.
    assert report["compliance_bp"] == 6000
    outstanding = documents_reports.acknowledgement_report(dconn, outstanding_only=True)
    assert [e["number"] for e in outstanding["documents"]] == [second["number"]]
    # Totals still describe the whole register under outstanding_only.
    assert outstanding["total_required"] == 5
    assert outstanding["total_acknowledged"] == 3
    single = documents_reports.acknowledgement_report(dconn, number=str(first["number"]))
    assert single["compliance_bp"] == 10000
    assert single["total_required"] == 2


def test_acknowledge_without_requirement_and_inactive_worker(
    dconn: sqlite3.Connection,
) -> None:
    doc = approved(dconn)
    with pytest.raises(StateError, match="not required to acknowledge"):
        documents.acknowledge(dconn, str(doc["number"]), worker_code="W-101")
    dconn.execute("UPDATE labour_workers SET status = 'left' WHERE code = 'W-106'")
    dconn.commit()
    with pytest.raises(StateError, match="cannot be required"):
        documents.require_acknowledgements(
            dconn, str(doc["number"]), worker_codes=["W-101", "W-106"]
        )
    # The whole request rolled back: W-101 was not half-required.
    report = documents_reports.acknowledgement_report(dconn)
    assert report["total_required"] == 0
    with pytest.raises(ValidationError, match="at most 1000"):
        documents.require_acknowledgements(dconn, str(doc["number"]), worker_codes=["W-101"] * 1001)


def test_new_version_acknowledgements_start_fresh(dconn: sqlite3.Connection) -> None:
    doc = approved(dconn)
    documents.require_acknowledgements(dconn, str(doc["number"]), worker_codes=["W-101", "W-102"])
    documents.acknowledge(dconn, str(doc["number"]), worker_code="W-101")
    documents.acknowledge(dconn, str(doc["number"]), worker_code="W-102")
    documents.add_version(dconn, str(doc["number"]), change_summary="Revision")
    documents.submit_for_review(dconn, str(doc["number"]))
    documents.approve_document(
        dconn, str(doc["number"]), approved_by="ops.manager", effective_date="2026-06-01"
    )
    # Version 2 has no requirements yet; version 1 compliance is history.
    report = documents_reports.acknowledgement_report(dconn)
    assert report["total_required"] == 0
    assert report["compliance_bp"] is None
    required = documents.require_acknowledgements(dconn, str(doc["number"]), worker_codes=["W-101"])
    assert required["version_no"] == 2
    assert required["created"] == 1
    report = documents_reports.acknowledgement_report(dconn)
    assert report["compliance_bp"] == 0


def test_seeded_register_reports_reconcile(dconn: sqlite3.Connection) -> None:
    """Random register: summary, review, and ack totals agree."""
    rng = random.Random(20261226)
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=3)
    approved_numbers: list[str] = []
    for index in range(24):
        doc = approved(
            dconn,
            title=f"Procedure {index}",
            effective_date=f"202{index % 6}-{(index % 12) + 1:02d}-15",
        )
        number = str(doc["number"])
        if index % 4 == 3:
            documents.make_obsolete(dconn, number, reason="Superseded", on_date="2024-03-01")
        else:
            approved_numbers.append(number)
            codes = [f"W-{101 + offset}" for offset in range(rng.randrange(1, 5))]
            documents.require_acknowledgements(dconn, number, worker_codes=codes)
            for code in codes:
                if rng.random() < 0.5:
                    documents.acknowledge(dconn, number, worker_code=code)
    summary = documents_reports.register_summary(dconn)
    assert summary["documents"] == 24
    assert summary["by_status"] == {"approved": 18, "obsolete": 6}
    review = documents_reports.review_due_report(dconn, as_of="2027-01-01", within_days=3650)
    assert {e["number"] for e in review["documents"]} == set(approved_numbers)
    ack = documents_reports.acknowledgement_report(dconn)
    assert ack["total_required"] == sum(e["required"] for e in ack["documents"])
    assert ack["total_acknowledged"] == sum(e["acknowledged"] for e in ack["documents"])
    assert ack["compliance_bp"] == ack["total_acknowledged"] * 10000 // ack["total_required"]
    disposition = documents_reports.disposition_due_report(dconn, as_of="2027-03-01")
    assert disposition["due_count"] == 6  # 2024-03-01 + 3 years reached
