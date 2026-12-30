"""Service tests for the document register and retention."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import documents, documents_reports, labour, sites
from frostline.documents_schema import apply_documents_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_documents_schema(conn)
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    labour.create_worker(conn, code="W-101", name="Ana Ruiz", role="picker")
    labour.create_worker(conn, code="W-102", name="Ben Osei", role="picker")
    yield conn


def approved_document(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "title": "Chamber defrost procedure",
        "category": "PROCEDURE",
        "owner": "qa.lead",
        "site_code": "NORTH",
    }
    defaults.update(kwargs)
    created = documents.create_document(conn, **defaults)  # type: ignore[arg-type]
    documents.submit_for_review(conn, str(created["number"]))
    return documents.approve_document(
        conn,
        str(created["number"]),
        approved_by="ops.manager",
        effective_date="2026-01-15",
    )


def test_schema_guard_and_idempotent_apply(conn: sqlite3.Connection) -> None:
    for table in (
        "document_acknowledgements",
        "document_versions",
        "documents",
        "document_retention_policies",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    with pytest.raises(DatabaseError, match="document tables are missing"):
        documents.create_document(conn, title="SOP", category="PROCEDURE", owner="qa.lead")
    apply_documents_schema(conn)
    apply_documents_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE document_versions")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_documents_schema(conn)


def test_register_workflow_and_review_date(dconn: sqlite3.Connection) -> None:
    created = documents.create_document(
        dconn,
        title="Chamber defrost procedure",
        category="procedure",
        owner="qa.lead",
        site_code="north",
        review_interval_months=6,
    )
    assert created["number"].endswith("-0001")  # type: ignore[union-attr]
    assert created["status"] == "draft"
    assert created["category"] == "PROCEDURE"
    assert created["site_code"] == "NORTH"
    assert created["current_version"] == 1

    with pytest.raises(StateError, match="only a in_review"):
        documents.approve_document(dconn, str(created["number"]), approved_by="ops.manager")
    documents.submit_for_review(dconn, str(created["number"]))
    with pytest.raises(StateError, match="only a draft"):
        documents.submit_for_review(dconn, str(created["number"]))
    approved = documents.approve_document(
        dconn,
        str(created["number"]),
        approved_by="ops.manager",
        effective_date="2026-01-31",
    )
    assert approved["status"] == "approved"
    assert approved["effective_date"] == "2026-01-31"
    # Six months from 31 Jan clamps to 31 Jul, not a spill into August.
    assert approved["review_due_date"] == "2026-07-31"
    with pytest.raises(StateError, match="only draft or in-review documents"):
        documents.update_document(dconn, str(created["number"]), title="Renamed")


def test_return_to_draft_and_update(dconn: sqlite3.Connection) -> None:
    created = documents.create_document(
        dconn, title="Forklift checks", category="FORM", owner="qa.lead"
    )
    documents.submit_for_review(dconn, str(created["number"]))
    returned = documents.return_to_draft(dconn, str(created["number"]), reason="Needs photos")
    assert returned["status"] == "draft"
    updated = documents.update_document(
        dconn,
        str(created["number"]),
        title="Forklift daily checks",
        owner="wh.lead",
        site_code="NORTH",
    )
    assert updated["title"] == "Forklift daily checks"
    assert updated["owner"] == "wh.lead"
    cleared = documents.update_document(dconn, str(created["number"]), clear_site=True)
    assert cleared["site_code"] is None
    with pytest.raises(ValidationError, match="nothing to update"):
        documents.update_document(dconn, str(created["number"]))
    with pytest.raises(NotFoundError, match="site not found"):
        documents.update_document(dconn, str(created["number"]), site_code="SOUTH")


def test_new_version_restarts_review_cycle(dconn: sqlite3.Connection) -> None:
    approved = approved_document(dconn)
    documents.require_acknowledgements(dconn, str(approved["number"]), worker_codes=["W-101"])
    documents.acknowledge(dconn, str(approved["number"]), worker_code="W-101")
    revised = documents.add_version(
        dconn,
        str(approved["number"]),
        change_summary="New defrost timings",
        author="qa.lead",
    )
    assert revised["status"] == "draft"
    assert revised["current_version"] == 2
    assert revised["approved_at"] == ""
    versions = documents.list_versions(dconn, str(approved["number"]))
    assert [v["version_no"] for v in versions] == [1, 2]
    assert versions[0]["superseded_at"] != ""
    assert versions[1]["current"] is True
    # The version-1 acknowledgement is history, not current compliance.
    report = documents_reports.acknowledgement_report(dconn)
    assert report["total_required"] == 0
    assert report["compliance_bp"] is None


def test_retention_policy_and_disposition(dconn: sqlite3.Connection) -> None:
    policy = documents.set_retention_policy(
        dconn, category="procedure", retention_years=7, description="QA records"
    )
    assert policy["category"] == "PROCEDURE"
    replaced = documents.set_retention_policy(
        dconn, category="PROCEDURE", retention_years=5, disposition_action="archive"
    )
    assert replaced["retention_years"] == 5
    assert replaced["disposition_action"] == "archive"
    assert len(documents.list_retention_policies(dconn)) == 1
    with pytest.raises(ValidationError, match="retention years"):
        documents.set_retention_policy(dconn, category="FORM", retention_years=0)
    with pytest.raises(ValidationError, match="disposition action"):
        documents.set_retention_policy(
            dconn, category="FORM", retention_years=3, disposition_action="burn"
        )

    approved = approved_document(dconn)
    with pytest.raises(StateError, match="only an obsolete"):
        documents.dispose_document(
            dconn,
            str(approved["number"]),
            method="destroy",
            disposed_by="qa.lead",
            on_date="2026-06-01",
        )
    obsolete = documents.make_obsolete(
        dconn,
        str(approved["number"]),
        reason="Replaced by DOC-2026-0002",
        on_date="2020-02-29",
    )
    assert obsolete["disposition_due_date"] == "2025-02-28"
    with pytest.raises(StateError, match="retained until 2025-02-28"):
        documents.dispose_document(
            dconn,
            str(approved["number"]),
            method="archive",
            disposed_by="qa.lead",
            on_date="2025-02-27",
        )
    disposed = documents.dispose_document(
        dconn,
        str(approved["number"]),
        method="archive",
        disposed_by="qa.lead",
        on_date="2025-02-28",
    )
    assert disposed["disposed_date"] == "2025-02-28"
    with pytest.raises(ConflictError, match="already disposed"):
        documents.dispose_document(
            dconn,
            str(approved["number"]),
            method="archive",
            disposed_by="qa.lead",
            on_date="2025-03-01",
        )
    with pytest.raises(StateError, match="already obsolete"):
        documents.make_obsolete(dconn, str(approved["number"]), reason="Again")


def test_disposition_without_policy_is_refused(dconn: sqlite3.Connection) -> None:
    approved = approved_document(dconn, category="CERTIFICATE")
    obsolete = documents.make_obsolete(
        dconn, str(approved["number"]), reason="Expired", on_date="2020-01-01"
    )
    assert obsolete["disposition_due_date"] == ""
    with pytest.raises(StateError, match="no retention policy"):
        documents.dispose_document(
            dconn,
            str(approved["number"]),
            method="destroy",
            disposed_by="qa.lead",
            on_date="2026-01-01",
        )
    report = documents_reports.disposition_due_report(dconn, as_of="2026-01-01")
    assert report["due_count"] == 0
    assert report["no_policy_count"] == 1
    assert report["no_policy"][0]["blocked_reason"] == "no_retention_policy"


def test_legal_hold_blocks_disposition(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=1)
    approved = approved_document(dconn)
    documents.make_obsolete(
        dconn, str(approved["number"]), reason="Superseded", on_date="2024-03-01"
    )
    held = documents.place_legal_hold(dconn, str(approved["number"]), reason="Customer claim 441")
    assert held["legal_hold"] is True
    with pytest.raises(ConflictError, match="already on legal hold"):
        documents.place_legal_hold(dconn, str(approved["number"]), reason="Again")
    with pytest.raises(StateError, match="legal hold"):
        documents.dispose_document(
            dconn,
            str(approved["number"]),
            method="destroy",
            disposed_by="qa.lead",
            on_date="2026-01-01",
        )
    report = documents_reports.disposition_due_report(dconn, as_of="2026-01-01")
    assert report["due_count"] == 0
    assert report["on_hold_count"] == 1
    released = documents.release_legal_hold(dconn, str(approved["number"]), reason="Claim settled")
    assert released["legal_hold"] is False
    with pytest.raises(StateError, match="not on legal hold"):
        documents.release_legal_hold(dconn, str(approved["number"]), reason="Again")
    disposed = documents.dispose_document(
        dconn,
        str(approved["number"]),
        method="destroy",
        disposed_by="qa.lead",
        on_date="2026-01-01",
    )
    assert disposed["disposition_method"] == "destroy"


def test_acknowledgement_tracking(dconn: sqlite3.Connection) -> None:
    created = documents.create_document(
        dconn, title="PPE rules", category="POLICY", owner="qa.lead"
    )
    with pytest.raises(StateError, match="only an approved"):
        documents.require_acknowledgements(dconn, str(created["number"]), worker_codes=["W-101"])
    approved = approved_document(dconn, title="PPE rules", category="POLICY")
    required = documents.require_acknowledgements(
        dconn, str(approved["number"]), worker_codes=["W-101", "W-102", "W-101"]
    )
    assert required == {
        "number": approved["number"],
        "version_no": 1,
        "created": 2,
        "skipped": 1,
    }
    again = documents.require_acknowledgements(
        dconn, str(approved["number"]), worker_codes=["W-101"]
    )
    assert again["created"] == 0
    assert again["skipped"] == 1
    with pytest.raises(NotFoundError, match="worker not found"):
        documents.require_acknowledgements(dconn, str(approved["number"]), worker_codes=["W-999"])
    documents.acknowledge(dconn, str(approved["number"]), worker_code="W-101")
    with pytest.raises(ConflictError, match="already acknowledged"):
        documents.acknowledge(dconn, str(approved["number"]), worker_code="W-101")
    report = documents_reports.acknowledgement_report(dconn)
    assert report["total_required"] == 2
    assert report["total_acknowledged"] == 1
    assert report["compliance_bp"] == 5000
    outstanding = documents_reports.acknowledgement_report(dconn, outstanding_only=True)
    workers = outstanding["documents"][0]["outstanding_workers"]
    assert [w["worker_code"] for w in workers] == ["W-102"]


def test_review_and_disposition_reports(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(dconn, category="PROCEDURE", retention_years=2)
    approved = approved_document(dconn)  # effective 2026-01-15, review 2027-01-15
    report = documents_reports.review_due_report(dconn, as_of="2026-12-20", within_days=30)
    assert report["overdue_count"] == 0
    assert report["documents"][0]["number"] == approved["number"]
    assert report["documents"][0]["days_until_due"] == 26
    overdue = documents_reports.review_due_report(dconn, as_of="2027-02-01")
    assert overdue["overdue_count"] == 1
    assert overdue["documents"][0]["overdue"] is True

    old = approved_document(dconn, title="Old procedure")
    documents.make_obsolete(dconn, str(old["number"]), reason="Superseded", on_date="2024-06-01")
    disposition = documents_reports.disposition_due_report(dconn, as_of="2026-06-02")
    assert disposition["due_count"] == 1
    assert disposition["due"][0]["number"] == old["number"]
    assert disposition["due"][0]["days_overdue"] == 1
    summary = documents_reports.register_summary(dconn)
    assert summary["documents"] == 2
    assert summary["by_status"] == {"approved": 1, "obsolete": 1}
    assert summary["by_category"][0]["category"] == "PROCEDURE"


def test_hostile_inputs_are_typed(dconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="title"):
        documents.create_document(
            dconn,
            title=123,
            category="FORM",
            owner="qa.lead",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError, match="review interval"):
        documents.create_document(
            dconn,
            title="Form",
            category="FORM",
            owner="qa.lead",
            review_interval_months=True,  # type: ignore[arg-type]
        )
    with pytest.raises(NotFoundError, match="not found"):
        documents.get_document(dconn, "DOC-2026-9999")
    created = documents.create_document(dconn, title="Form", category="FORM", owner="qa.lead")
    with pytest.raises(ValidationError, match="in the future"):
        documents.make_obsolete(dconn, str(created["number"]), reason="x", on_date="2999-01-01")
    with pytest.raises(ValidationError, match="legal_hold must be"):
        documents.list_documents(dconn, legal_hold="yes")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="worker_codes"):
        documents.require_acknowledgements(dconn, str(created["number"]), worker_codes=[])
