"""Deep boundary tests for onboarding approval gates and expiry edges."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from frostline import catalog, onboarding
from frostline.errors import StateError, ValidationError
from frostline.onboarding_schema import apply_onboarding_schema

ON = "2026-12-26"
ITEMS = [
    {
        "item_code": "LICENCE",
        "label": "Trade licence",
        "kind": "licence",
        "required": True,
        "requires_expiry": True,
    },
    {
        "item_code": "INSURANCE",
        "label": "Goods insurance",
        "kind": "insurance",
        "required": True,
        "requires_expiry": True,
    },
    {"item_code": "TAX-ID", "label": "Tax id", "kind": "tax_id", "required": True},
    {"item_code": "REFERENCES", "label": "References", "kind": "other", "required": False},
]


@pytest.fixture()
def oconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_onboarding_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    onboarding.create_template(
        conn, code="STANDARD", name="Standard", items=ITEMS, review_interval_days=365
    )
    yield conn


def open_case(conn: sqlite3.Connection, customer: str = "ACME") -> str:
    case = onboarding.open_case(conn, customer_code=customer, template_code="STANDARD")
    return str(case["number"])


def paper(
    conn: sqlite3.Connection,
    number: str,
    *,
    licence_expires: str = "2028-01-01",
    insurance_expires: str = "2027-06-01",
    verify_on: str = ON,
) -> None:
    onboarding.record_document(conn, number, "LICENCE", reference="L1", expires_at=licence_expires)
    onboarding.record_document(
        conn, number, "INSURANCE", reference="P1", expires_at=insurance_expires
    )
    onboarding.record_document(conn, number, "TAX-ID", reference="T1")
    for item in ("LICENCE", "INSURANCE", "TAX-ID"):
        onboarding.verify_document(conn, number, item, on_date=verify_on)


def approved(conn: sqlite3.Connection, customer: str = "ACME", **kwargs: str) -> str:
    number = open_case(conn, customer)
    paper(conn, number, **kwargs)
    onboarding.set_risk_rating(conn, number, risk_rating="low")
    onboarding.submit_case(conn, number)
    onboarding.approve_case(conn, number, on_date=ON)
    return number


def test_verify_on_expiry_day_itself_passes_day_after_refuses(
    oconn: sqlite3.Connection,
) -> None:
    number = open_case(oconn)
    onboarding.record_document(oconn, number, "INSURANCE", reference="P1", expires_at="2026-06-01")
    verified = onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-06-01")
    doc = next(d for d in verified["documents"] if d["item_code"] == "INSURANCE")
    assert doc["status"] == "verified"
    onboarding.record_document(oconn, number, "LICENCE", reference="L1", expires_at="2026-06-01")
    with pytest.raises(ValidationError, match="expired"):
        onboarding.verify_document(oconn, number, "LICENCE", on_date="2026-06-02")


def test_verify_on_issue_day_passes_day_before_refuses(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    onboarding.record_document(oconn, number, "TAX-ID", reference="T1", issued_at="2026-12-26")
    with pytest.raises(ValidationError, match="issued"):
        onboarding.verify_document(oconn, number, "TAX-ID", on_date="2026-12-25")
    verified = onboarding.verify_document(oconn, number, "TAX-ID", on_date="2026-12-26")
    doc = next(d for d in verified["documents"] if d["item_code"] == "TAX-ID")
    assert doc["status"] == "verified"


def test_record_issued_equals_expires_is_a_one_day_document(
    oconn: sqlite3.Connection,
) -> None:
    number = open_case(oconn)
    onboarding.record_document(
        oconn,
        number,
        "INSURANCE",
        reference="P1",
        issued_at="2026-01-01",
        expires_at="2026-01-01",
    )
    verified = onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-01-01")
    doc = next(d for d in verified["documents"] if d["item_code"] == "INSURANCE")
    assert doc["status"] == "verified"


def test_approval_on_expiry_day_then_blocked_next_day(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    paper(oconn, number, insurance_expires=ON, verify_on=ON)
    onboarding.set_risk_rating(oconn, number, risk_rating="high")
    onboarding.submit_case(oconn, number)
    case = onboarding.approve_case(oconn, number, on_date=ON)
    assert case["status"] == "approved"
    # Review lands on the expiry that falls today, not a year out.
    assert case["next_review_at"] == ON
    assert onboarding.customer_compliance(oconn, "ACME", as_of=ON)["blocked"] is False
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2026-12-27")
    assert flag["blocked"] is True
    assert any("INSURANCE expired" in reason for reason in flag["block_reasons"])


def test_approval_refused_when_verified_paper_expired_since_verify(
    oconn: sqlite3.Connection,
) -> None:
    number = open_case(oconn)
    paper(oconn, number, insurance_expires="2026-01-10", verify_on="2026-01-01")
    onboarding.set_risk_rating(oconn, number, risk_rating="low")
    onboarding.submit_case(oconn, number)
    with pytest.raises(StateError, match="expired: INSURANCE"):
        onboarding.approve_case(oconn, number, on_date="2026-01-11")
    # Still in review; renewing and verifying unblocks approval.
    onboarding.record_document(oconn, number, "INSURANCE", reference="P2", expires_at="2028-01-10")
    onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-01-11")
    assert onboarding.approve_case(oconn, number, on_date="2026-01-11")["status"] == "approved"


def test_submit_needs_paper_in_hand_not_verified(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    onboarding.record_document(oconn, number, "LICENCE", reference="L1", expires_at="2028-01-01")
    onboarding.record_document(oconn, number, "INSURANCE", reference="P1", expires_at="2027-06-01")
    with pytest.raises(StateError, match="TAX-ID"):
        onboarding.submit_case(oconn, number)
    onboarding.waive_document(oconn, number, "TAX-ID", reason="sole trader, no tax id")
    assert onboarding.submit_case(oconn, number)["status"] == "in_review"
    # Waived required paper also satisfies approval once the rest verifies.
    onboarding.verify_document(oconn, number, "LICENCE", on_date=ON)
    onboarding.verify_document(oconn, number, "INSURANCE", on_date=ON)
    onboarding.set_risk_rating(oconn, number, risk_rating="medium")
    assert onboarding.approve_case(oconn, number, on_date=ON)["status"] == "approved"


def test_rejected_required_document_blocks_submit_and_approval(
    oconn: sqlite3.Connection,
) -> None:
    number = open_case(oconn)
    paper(oconn, number)
    onboarding.reject_document(oconn, number, "INSURANCE", reason="wrong insured")
    with pytest.raises(StateError, match="INSURANCE"):
        onboarding.submit_case(oconn, number)


def test_optional_document_never_blocks(oconn: sqlite3.Connection) -> None:
    number = approved(oconn)
    flag = onboarding.customer_compliance(oconn, "ACME", as_of=ON)
    assert flag["blocked"] is False
    case = onboarding.get_case(oconn, number)
    assert case["required_satisfied"] == case["required_total"] == 3


def test_waived_required_with_past_expiry_does_not_block(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    onboarding.record_document(oconn, number, "LICENCE", reference="L1", expires_at="2028-01-01")
    onboarding.record_document(oconn, number, "INSURANCE", reference="P1", expires_at="2020-01-01")
    onboarding.record_document(oconn, number, "TAX-ID", reference="T1")
    onboarding.waive_document(oconn, number, "INSURANCE", reason="self-insured group")
    onboarding.verify_document(oconn, number, "LICENCE", on_date=ON)
    onboarding.verify_document(oconn, number, "TAX-ID", on_date=ON)
    onboarding.set_risk_rating(oconn, number, risk_rating="low")
    onboarding.submit_case(oconn, number)
    onboarding.approve_case(oconn, number, on_date=ON)
    assert onboarding.customer_compliance(oconn, "ACME", as_of="2027-01-01")["blocked"] is False
    alerts = onboarding.document_expiry_alerts(oconn, as_of="2027-01-01", within_days=365)
    assert all(alert["item_code"] != "INSURANCE" for alert in alerts["alerts"])


def test_warning_window_exactly_thirty_days(oconn: sqlite3.Connection) -> None:
    approved(oconn, insurance_expires="2027-01-25")
    flag = onboarding.customer_compliance(oconn, "ACME", as_of=ON)
    assert any("INSURANCE expires" in warning for warning in flag["warnings"])
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2026-12-25")
    assert flag["warnings"] == []
    # On the expiry day itself it is still a warning, not a block.
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2027-01-25")
    assert flag["blocked"] is False
    assert any("INSURANCE expires" in warning for warning in flag["warnings"])


def test_expiry_alerts_window_edges(oconn: sqlite3.Connection) -> None:
    approved(oconn, insurance_expires="2027-01-25")
    alerts = onboarding.document_expiry_alerts(oconn, as_of=ON, within_days=29)
    assert alerts["alerts"] == []
    alerts = onboarding.document_expiry_alerts(oconn, as_of=ON, within_days=30)
    assert alerts["expiring_count"] == 1
    assert alerts["alerts"][0]["days_left"] == 30
    assert alerts["alerts"][0]["expired"] is False
    alerts = onboarding.document_expiry_alerts(oconn, as_of="2027-01-25", within_days=0)
    assert alerts["alerts"][0]["days_left"] == 0
    assert alerts["alerts"][0]["expired"] is False
    alerts = onboarding.document_expiry_alerts(oconn, as_of="2027-01-26", within_days=0)
    assert alerts["expired_count"] == 1
    assert alerts["alerts"][0]["days_left"] == -1
    with pytest.raises(ValidationError):
        onboarding.document_expiry_alerts(oconn, within_days=3651)
    with pytest.raises(ValidationError):
        onboarding.document_expiry_alerts(oconn, within_days=True)  # type: ignore[arg-type]


def test_expiry_alerts_exclude_rejected_and_unverified(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn, "BETA")
    onboarding.record_document(oconn, number, "INSURANCE", reference="P1", expires_at="2027-01-10")
    onboarding.verify_document(oconn, number, "INSURANCE", on_date=ON)
    onboarding.record_document(oconn, number, "LICENCE", reference="L1", expires_at="2027-01-10")
    alerts = onboarding.document_expiry_alerts(oconn, as_of=ON, within_days=30)
    assert [alert["item_code"] for alert in alerts["alerts"]] == ["INSURANCE"]
    onboarding.reject_case(oconn, number, reason="not proceeding")
    alerts = onboarding.document_expiry_alerts(oconn, as_of=ON, within_days=30)
    assert alerts["alerts"] == []


def test_review_due_edges_and_suspended_included(oconn: sqlite3.Connection) -> None:
    number = approved(oconn)  # next review 2027-06-01 (insurance expiry)
    due = onboarding.review_due_report(oconn, as_of="2027-05-02", within_days=29)
    assert due["due_count"] == 0
    due = onboarding.review_due_report(oconn, as_of="2027-05-02", within_days=30)
    assert due["cases"][0]["days_until_review"] == 30
    assert due["cases"][0]["overdue"] is False
    due = onboarding.review_due_report(oconn, as_of="2027-06-01", within_days=0)
    assert due["cases"][0]["days_until_review"] == 0
    assert due["overdue_count"] == 0
    onboarding.suspend_case(oconn, number, reason="query")
    due = onboarding.review_due_report(oconn, as_of="2027-06-02", within_days=0)
    assert due["overdue_count"] == 1
    assert due["cases"][0]["case_status"] == "suspended"
    assert due["cases"][0]["days_until_review"] == -1


def test_review_interval_wins_when_expiries_are_far(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    paper(oconn, number, licence_expires="2030-01-01", insurance_expires="2030-06-01")
    onboarding.set_risk_rating(oconn, number, risk_rating="low")
    onboarding.submit_case(oconn, number)
    case = onboarding.approve_case(oconn, number, on_date=ON)
    assert case["next_review_at"] == "2027-12-26"


def test_complete_review_on_expiry_day_and_next_review(oconn: sqlite3.Connection) -> None:
    number = open_case(oconn)
    paper(oconn, number, insurance_expires="2026-06-01", verify_on="2026-01-01")
    onboarding.set_risk_rating(oconn, number, risk_rating="low")
    onboarding.submit_case(oconn, number)
    onboarding.approve_case(oconn, number, on_date="2026-01-01")
    reviewed = onboarding.complete_review(oconn, number, on_date="2026-06-01")
    # Insurance expires that day, so the next review is that same day.
    assert reviewed["next_review_at"] == "2026-06-01"
    with pytest.raises(StateError, match="expired"):
        onboarding.complete_review(oconn, number, on_date="2026-06-02")


def test_renewal_on_approved_case_blocks_until_verified(oconn: sqlite3.Connection) -> None:
    number = approved(oconn)
    onboarding.record_document(oconn, number, "INSURANCE", reference="P2", expires_at="2028-06-01")
    flag = onboarding.customer_compliance(oconn, "ACME", as_of=ON)
    assert flag["blocked"] is True
    assert any("INSURANCE is received" in reason for reason in flag["block_reasons"])
    onboarding.verify_document(oconn, number, "INSURANCE", on_date=ON)
    assert onboarding.customer_compliance(oconn, "ACME", as_of=ON)["blocked"] is False
    # next_review_at does not move until a review is completed.
    assert onboarding.get_case(oconn, number)["next_review_at"] == "2027-06-01"


def test_compliance_report_closed_customer_not_counted_blocked(
    oconn: sqlite3.Connection,
) -> None:
    approved(oconn)
    catalog.set_customer_status(oconn, "BETA", "closed")
    report = onboarding.compliance_report(oconn, as_of=ON)
    assert report["customer_count"] == 2
    assert report["blocked_count"] == 0  # BETA has no case but is closed
    beta = next(row for row in report["customers"] if row["customer_code"] == "BETA")
    assert beta["blocked"] is True
    assert beta["customer_status"] == "closed"


def test_seeded_expiry_model_reconciles(oconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    base = date(2026, 12, 26)
    expected_alerts: list[tuple[str, int]] = []
    for index in range(8):
        code = f"CUST{index}"
        catalog.create_customer(oconn, code=code, name=f"Customer {index}", billing_terms_days=30)
        number = open_case(oconn, code)
        offset = rng.randint(-10, 60)
        expires = (base + timedelta(days=offset)).isoformat()
        onboarding.record_document(oconn, number, "INSURANCE", reference="P", expires_at=expires)
        if offset >= 0:
            onboarding.verify_document(oconn, number, "INSURANCE", on_date=ON)
            if offset <= 30:
                expected_alerts.append((code, offset))
    alerts = onboarding.document_expiry_alerts(oconn, as_of=ON, within_days=30)["alerts"]
    got = [(str(alert["customer_code"]), int(alert["days_left"])) for alert in alerts]
    assert sorted(got) == sorted(expected_alerts)
    assert got == sorted(got, key=lambda item: item[1])
