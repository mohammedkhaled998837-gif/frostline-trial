"""Service tests for onboarding cases and compliance documents."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import catalog, onboarding
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.onboarding_schema import apply_onboarding_schema

ITEMS = [
    {
        "item_code": "TRADE-LICENCE",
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
    {
        "item_code": "FOOD-SAFETY",
        "label": "Food safety certificate",
        "kind": "food_safety",
        "required": True,
        "requires_expiry": True,
    },
    {"item_code": "TAX-ID", "label": "Tax id", "kind": "tax_id", "required": True},
    {"item_code": "REFERENCES", "label": "Trade references", "kind": "other", "required": False},
]


@pytest.fixture()
def oconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_onboarding_schema(conn)
    catalog.create_customer(conn, code="ACME", name="Acme Foods", billing_terms_days=30)
    catalog.create_customer(conn, code="BETA", name="Beta Retail", billing_terms_days=30)
    onboarding.create_template(
        conn, code="STANDARD", name="Standard customer", items=ITEMS, review_interval_days=365
    )
    yield conn


def record_all(conn: sqlite3.Connection, number: str, *, insurance_expires: str = "2027-06-01"):
    onboarding.record_document(
        conn, number, "TRADE-LICENCE", reference="LIC-1", expires_at="2028-01-01"
    )
    onboarding.record_document(
        conn, number, "INSURANCE", reference="POL-9", expires_at=insurance_expires
    )
    onboarding.record_document(
        conn, number, "FOOD-SAFETY", reference="HACCP-2", expires_at="2027-12-01"
    )
    onboarding.record_document(conn, number, "TAX-ID", reference="TAX-55")


def verify_all(conn: sqlite3.Connection, number: str, *, on_date: str = "2026-12-26"):
    for item in ("TRADE-LICENCE", "INSURANCE", "FOOD-SAFETY", "TAX-ID"):
        onboarding.verify_document(conn, number, item, on_date=on_date)


def approved_case(conn: sqlite3.Connection, customer: str = "ACME") -> dict:
    case = onboarding.open_case(conn, customer_code=customer, template_code="STANDARD")
    record_all(conn, case["number"])
    verify_all(conn, case["number"])
    onboarding.set_risk_rating(conn, case["number"], risk_rating="low")
    onboarding.submit_case(conn, case["number"])
    return onboarding.approve_case(conn, case["number"], on_date="2026-12-26")


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "onboarding_documents",
        "onboarding_cases",
        "onboarding_template_items",
        "onboarding_templates",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        onboarding.list_templates(conn)
    apply_onboarding_schema(conn)
    apply_onboarding_schema(conn)  # idempotent
    assert onboarding.list_templates(conn) == []
    conn.execute("DROP TABLE onboarding_documents")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_onboarding_schema(conn)


def test_template_registry_and_retirement(oconn: sqlite3.Connection) -> None:
    template = onboarding.get_template(oconn, "standard")
    assert template["review_interval_days"] == 365
    assert template["items"][0]["item_code"] == "FOOD-SAFETY"
    with pytest.raises(ConflictError):
        onboarding.create_template(oconn, code="STANDARD", name="Again", items=ITEMS)
    with pytest.raises(ValidationError):
        onboarding.create_template(oconn, code="EMPTY", name="Empty", items=[])
    with pytest.raises(ValidationError):
        onboarding.create_template(
            oconn,
            code="DUP",
            name="Dup",
            items=[ITEMS[0], ITEMS[0]],
        )
    with pytest.raises(ValidationError):
        onboarding.create_template(
            oconn, code="BADKIND", name="Bad", items=[{**ITEMS[0], "kind": "passport"}]
        )
    retired = onboarding.set_template_status(oconn, "STANDARD", status="retired")
    assert retired["retired_at"]
    again = onboarding.set_template_status(oconn, "STANDARD", status="retired")
    assert again["status"] == "retired"
    with pytest.raises(StateError):
        onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    onboarding.set_template_status(oconn, "STANDARD", status="active")
    assert [t["code"] for t in onboarding.list_templates(oconn, search="standard")] == ["STANDARD"]


def test_case_open_snapshots_items_and_one_live_case(oconn: sqlite3.Connection) -> None:
    case = onboarding.open_case(oconn, customer_code="acme", template_code="STANDARD")
    assert case["number"].startswith("ONB-")
    assert case["status"] == "draft"
    assert case["required_total"] == 4
    assert case["required_satisfied"] == 0
    assert {doc["status"] for doc in case["documents"]} == {"pending"}
    with pytest.raises(ConflictError):
        onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    with pytest.raises(NotFoundError):
        onboarding.open_case(oconn, customer_code="NOPE", template_code="STANDARD")
    catalog.set_customer_status(oconn, "BETA", "closed")
    with pytest.raises(StateError):
        onboarding.open_case(oconn, customer_code="BETA", template_code="STANDARD")
    # Rejecting frees the customer to open a fresh case.
    onboarding.reject_case(oconn, case["number"], reason="wrong entity")
    fresh = onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    assert fresh["number"] != case["number"]
    with pytest.raises(StateError):
        onboarding.record_document(oconn, case["number"], "TAX-ID", reference="X")
    assert [c["number"] for c in onboarding.list_cases(oconn, status="rejected")] == [
        case["number"]
    ]


def test_document_lifecycle_and_gates(oconn: sqlite3.Connection) -> None:
    case = onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    number = case["number"]
    with pytest.raises(StateError):
        onboarding.submit_case(oconn, number)
    with pytest.raises(StateError):
        onboarding.verify_document(oconn, number, "INSURANCE")
    onboarding.record_document(oconn, number, "INSURANCE", reference="POL-9")
    with pytest.raises(ValidationError, match="expiry"):
        onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-12-26")
    onboarding.record_document(
        oconn, number, "INSURANCE", reference="POL-9", expires_at="2026-01-01"
    )
    with pytest.raises(ValidationError, match="expired"):
        onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-12-26")
    with pytest.raises(ValidationError):
        onboarding.record_document(
            oconn, number, "INSURANCE", issued_at="2027-01-01", expires_at="2026-01-01"
        )
    onboarding.record_document(
        oconn, number, "INSURANCE", reference="POL-10", expires_at="2027-06-01"
    )
    rejected = onboarding.reject_document(
        oconn, number, "INSURANCE", reason="named insured is a different company"
    )
    doc = next(d for d in rejected["documents"] if d["item_code"] == "INSURANCE")
    assert doc["status"] == "rejected"
    assert "different company" in doc["rejection_reason"]
    onboarding.record_document(
        oconn, number, "INSURANCE", reference="POL-11", expires_at="2027-06-01"
    )
    verified = onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-12-26")
    doc = next(d for d in verified["documents"] if d["item_code"] == "INSURANCE")
    assert doc["status"] == "verified"
    assert doc["verified_by"] == "operator"
    with pytest.raises(StateError):
        onboarding.waive_document(oconn, number, "INSURANCE", reason="n/a")
    waived = onboarding.waive_document(oconn, number, "REFERENCES", reason="known group company")
    doc = next(d for d in waived["documents"] if d["item_code"] == "REFERENCES")
    assert doc["status"] == "waived"


def test_approval_workflow_and_review_date(oconn: sqlite3.Connection) -> None:
    case = onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    number = case["number"]
    record_all(oconn, number)
    onboarding.submit_case(oconn, number)
    with pytest.raises(StateError, match="risk rating"):
        onboarding.approve_case(oconn, number, on_date="2026-12-26")
    onboarding.set_risk_rating(oconn, number, risk_rating="medium")
    with pytest.raises(StateError, match="not verified"):
        onboarding.approve_case(oconn, number, on_date="2026-12-26")
    verify_all(oconn, number)
    approved = onboarding.approve_case(oconn, number, on_date="2026-12-26")
    assert approved["status"] == "approved"
    # Review lands at the first required expiry (insurance), not +365d.
    assert approved["next_review_at"] == "2027-06-01"
    assert approved["required_satisfied"] == 4
    with pytest.raises(StateError):
        onboarding.approve_case(oconn, number)
    with pytest.raises(StateError):
        onboarding.reject_case(oconn, number, reason="too late")
    with pytest.raises(StateError):
        onboarding.add_document(oconn, number, item_code="EXTRA", label="Extra")


def test_suspend_reinstate_and_renewal(oconn: sqlite3.Connection) -> None:
    case = approved_case(oconn)
    number = case["number"]
    suspended = onboarding.suspend_case(oconn, number, reason="insurance query")
    assert suspended["status"] == "suspended"
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2026-12-27")
    assert flag["blocked"] is True
    assert any("suspended" in reason for reason in flag["block_reasons"])
    # Renewal while suspended: new copy is unverified until checked.
    onboarding.record_document(
        oconn, number, "INSURANCE", reference="POL-12", expires_at="2028-06-01"
    )
    with pytest.raises(StateError, match="not verified"):
        onboarding.reinstate_case(oconn, number, on_date="2026-12-27")
    onboarding.verify_document(oconn, number, "INSURANCE", on_date="2026-12-27")
    reinstated = onboarding.reinstate_case(oconn, number, on_date="2026-12-27")
    assert reinstated["status"] == "approved"
    assert reinstated["suspended_at"] == ""
    assert onboarding.customer_compliance(oconn, "ACME", as_of="2026-12-27")["blocked"] is False


def test_compliance_flag_states(oconn: sqlite3.Connection) -> None:
    # No case at all.
    flag = onboarding.customer_compliance(oconn, "BETA", as_of="2026-12-26")
    assert flag["blocked"] is True
    assert flag["block_reasons"] == ["no onboarding case"]
    case = approved_case(oconn)
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2026-12-26")
    assert flag["blocked"] is False
    assert flag["warnings"] == []
    # Insurance expiring within 30 days is a warning, not a block.
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2027-05-20")
    assert flag["blocked"] is False
    assert any("INSURANCE expires" in warning for warning in flag["warnings"])
    # After expiry it blocks, and the review is overdue too.
    flag = onboarding.customer_compliance(oconn, "ACME", as_of="2027-06-02")
    assert flag["blocked"] is True
    assert any("INSURANCE expired" in reason for reason in flag["block_reasons"])
    assert any("review overdue" in warning for warning in flag["warnings"])
    assert case["number"] == flag["case_number"]


def test_reports(oconn: sqlite3.Connection) -> None:
    approved_case(oconn)
    onboarding.open_case(oconn, customer_code="BETA", template_code="STANDARD")
    report = onboarding.compliance_report(oconn, as_of="2026-12-26")
    assert report["customer_count"] == 2
    assert report["blocked_count"] == 1
    assert report["customers"][0]["customer_code"] == "BETA"  # blocked first

    alerts = onboarding.document_expiry_alerts(oconn, as_of="2027-05-20", within_days=30)
    assert alerts["expired_count"] == 0
    assert alerts["expiring_count"] == 1
    assert alerts["alerts"][0]["item_code"] == "INSURANCE"
    assert alerts["alerts"][0]["days_left"] == 12
    alerts = onboarding.document_expiry_alerts(oconn, as_of="2027-06-02", within_days=30)
    assert alerts["expired_count"] == 1
    assert alerts["alerts"][0]["expired"] is True

    due = onboarding.review_due_report(oconn, as_of="2027-05-20", within_days=30)
    assert due["due_count"] == 1
    assert due["overdue_count"] == 0
    assert due["cases"][0]["days_until_review"] == 12
    due = onboarding.review_due_report(oconn, as_of="2027-06-02", within_days=30)
    assert due["overdue_count"] == 1
    with pytest.raises(ValidationError):
        onboarding.review_due_report(oconn, within_days=-1)


def test_periodic_review_completion(oconn: sqlite3.Connection) -> None:
    case = approved_case(oconn)
    number = case["number"]
    # Expired insurance blocks the review stamp.
    with pytest.raises(StateError, match="expired"):
        onboarding.complete_review(oconn, number, on_date="2027-06-02")
    onboarding.record_document(
        oconn, number, "INSURANCE", reference="POL-13", expires_at="2028-06-01"
    )
    onboarding.verify_document(oconn, number, "INSURANCE", on_date="2027-06-02")
    reviewed = onboarding.complete_review(oconn, number, on_date="2027-06-02")
    assert reviewed["last_reviewed_at"]
    # Next review at food-safety expiry, sooner than the interval.
    assert reviewed["next_review_at"] == "2027-12-01"


def test_ad_hoc_document_and_hostile_input(oconn: sqlite3.Connection) -> None:
    case = onboarding.open_case(oconn, customer_code="ACME", template_code="STANDARD")
    number = case["number"]
    updated = onboarding.add_document(
        oconn, number, item_code="SITE-VISIT", label="Site visit report", required=False
    )
    assert any(doc["item_code"] == "SITE-VISIT" for doc in updated["documents"])
    with pytest.raises(ConflictError):
        onboarding.add_document(oconn, number, item_code="SITE-VISIT", label="Again")
    with pytest.raises(ValidationError):
        onboarding.create_template(
            oconn,
            code="HOSTILE",
            name="Hostile",
            items=[{**ITEMS[0], "required": "yes"}],
        )
    with pytest.raises(ValidationError):
        onboarding.record_document(oconn, number, "TAX-ID", issued_at=20261226)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        onboarding.set_risk_rating(oconn, number, risk_rating="extreme")
    with pytest.raises(NotFoundError):
        onboarding.get_case(oconn, "ONB-1999-9999")
