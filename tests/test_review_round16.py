"""Adversarial review of permits, documents, and risks (round 16).

Each defect test was written failing-first against the round-16
services; the race guards at the end pin behaviour that was already
sound. Angles: hostile falsy inputs silently meaning "now"/"none",
thread chronology, legal-hold and retention-policy bypasses,
workflow invariants, and report counts under truncation.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    chambers,
    documents,
    documents_reports,
    labour,
    permits,
    permits_reports,
    risks,
    sites,
)
from frostline import db as db_module
from frostline.errors import FrostlineError, StateError, ValidationError

START = "2026-01-05T08:00:00Z"
END = "2026-01-05T16:00:00Z"
HOSTILE_TIMES: list[object] = ["", "   ", 0, False, []]


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-24_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    yield conn


def ready_permit(conn: sqlite3.Connection, **kwargs: object) -> tuple[str, int, int]:
    defaults: dict[str, object] = {
        "permit_type": "hot_work",
        "work_description": "Weld evaporator bracket",
        "issuer": "jo",
        "acceptor": "sam",
        "valid_from": START,
        "valid_until": END,
        "chamber_code": "FZ-01",
    }
    defaults.update(kwargs)
    permit = permits.create_permit(conn, **defaults)  # type: ignore[arg-type]
    number = str(permit["number"])
    permits.add_hazard(conn, number, description="Sparks near packaging", risk_level="high")
    with_control = permits.add_control(conn, number, description="Fire watch posted")
    control_id = int(with_control["controls"][0]["id"])  # type: ignore[index]
    permits.confirm_control(conn, number, control_id, confirmed_by="jo", at=START)
    with_isolation = permits.add_isolation(conn, number, point="Evaporator fan breaker")
    isolation_id = int(with_isolation["isolations"][0]["id"])  # type: ignore[index]
    return number, control_id, isolation_id


def active_permit(conn: sqlite3.Connection, **kwargs: object) -> tuple[str, int]:
    number, _control_id, isolation_id = ready_permit(conn, **kwargs)
    permits.issue_permit(conn, number, at=START)
    permits.apply_isolation(conn, number, isolation_id, isolated_by="sam", at=START)
    permits.accept_permit(conn, number, at="2026-01-05T09:00:00Z")
    return number, isolation_id


# -- permits: hostile falsy inputs ------------------------------------


def test_permit_falsy_timestamps_do_not_mean_now(pconn: sqlite3.Connection) -> None:
    number, control_id, isolation_id = ready_permit(pconn)
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            permits.issue_permit(pconn, number, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            permits.confirm_control(
                pconn,
                number,
                control_id,
                confirmed_by="jo",
                at=hostile,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            permits.apply_isolation(
                pconn,
                number,
                isolation_id,
                isolated_by="sam",
                at=hostile,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            permits_reports.active_board(pconn, as_of=hostile)  # type: ignore[arg-type]
    permits.issue_permit(pconn, number, at=START)
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            permits.accept_permit(pconn, number, at=hostile)  # type: ignore[arg-type]
    permits.apply_isolation(pconn, number, isolation_id, isolated_by="sam", at=START)
    permits.accept_permit(pconn, number, at="2026-01-05T09:00:00Z")
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            permits.suspend_permit(
                pconn,
                number,
                reason="Alarm",
                at=hostile,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            permits.close_permit(
                pconn,
                number,
                handback_note="Done",
                at=hostile,  # type: ignore[arg-type]
            )
    permits.suspend_permit(pconn, number, reason="Alarm", at="2026-01-05T10:00:00Z")
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            permits.resume_permit(pconn, number, at=hostile)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            permits.restore_isolation(
                pconn,
                number,
                isolation_id,
                restored_by="sam",
                at=hostile,  # type: ignore[arg-type]
            )


def test_permit_empty_site_or_chamber_code_is_not_none(pconn: sqlite3.Connection) -> None:
    # An empty chamber code used to silently drop the chamber, losing
    # the overlap protection the permit was drafted for.
    for hostile in ("", "   ", 0, False):
        with pytest.raises(ValidationError):
            ready_permit(pconn, chamber_code=hostile, site_code="NORTH")
        with pytest.raises(ValidationError):
            ready_permit(pconn, site_code=hostile)


def test_permit_issuer_acceptor_spacing_evasion(pconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="different people"):
        ready_permit(pconn, issuer="Sam Reed", acceptor="Sam  Reed")
    number, _control_id, isolation_id = ready_permit(pconn, issuer="jo", acceptor="Sam Reed")
    permits.issue_permit(pconn, number, at=START)
    permits.apply_isolation(pconn, number, isolation_id, isolated_by="sam", at=START)
    accepted = permits.accept_permit(
        pconn, number, accepted_by="Sam   Reed", at="2026-01-05T09:00:00Z"
    )
    assert accepted["status"] == "active"


# -- permits: chronology ------------------------------------------------


def test_permit_accept_cannot_precede_issue(pconn: sqlite3.Connection) -> None:
    number, _control_id, isolation_id = ready_permit(pconn)
    permits.issue_permit(pconn, number, at="2026-01-05T10:00:00Z")
    permits.apply_isolation(pconn, number, isolation_id, isolated_by="sam", at=START)
    with pytest.raises(ValidationError, match="before issued"):
        permits.accept_permit(pconn, number, at="2026-01-05T09:00:00Z")


def test_permit_resume_cannot_precede_suspension(pconn: sqlite3.Connection) -> None:
    number, _isolation_id = active_permit(pconn)
    permits.suspend_permit(pconn, number, reason="Alarm", at="2026-01-05T11:00:00Z")
    with pytest.raises(ValidationError, match="before suspended"):
        permits.resume_permit(pconn, number, at="2026-01-05T10:30:00Z")


def test_permit_close_cannot_precede_acceptance_or_isolation(
    pconn: sqlite3.Connection,
) -> None:
    number, isolation_id = active_permit(pconn)
    # Accepted 09:00, isolation applied 08:00, issued 08:00: a handback
    # stamped 08:30 predates the acceptance it closes.
    with pytest.raises(ValidationError, match="before accepted"):
        permits.close_permit(
            pconn,
            number,
            handback_note="Done",
            restore_isolations=True,
            at="2026-01-05T08:30:00Z",
        )
    # Re-applying after a restore cannot be backdated before the restore.
    permits.suspend_permit(pconn, number, reason="Alarm", at="2026-01-05T10:00:00Z")
    permits.restore_isolation(
        pconn, number, isolation_id, restored_by="sam", at="2026-01-05T10:05:00Z"
    )
    with pytest.raises(ValidationError, match="before restored"):
        permits.apply_isolation(
            pconn, number, isolation_id, isolated_by="sam", at="2026-01-05T10:01:00Z"
        )


def test_permit_handback_restore_not_before_isolation(pconn: sqlite3.Connection) -> None:
    number, _control_id, isolation_id = ready_permit(pconn)
    permits.issue_permit(pconn, number, at=START)
    permits.apply_isolation(
        pconn, number, isolation_id, isolated_by="sam", at="2026-01-05T12:00:00Z"
    )
    # Closing an issued (never accepted) permit at 10:00 with handback
    # restoration would stamp the isolation restored before it was applied.
    with pytest.raises(ValidationError, match="before isolated"):
        permits.close_permit(
            pconn,
            number,
            handback_note="Work abandoned",
            restore_isolations=True,
            at="2026-01-05T10:00:00Z",
        )


def test_permit_expiry_alerts_calendar_edge(pconn: sqlite3.Connection) -> None:
    active_permit(pconn)
    alerts = permits_reports.expiry_alerts(pconn, within_hours=24, as_of="9999-12-31T12:00:00Z")
    assert alerts["expired_count"] == 1


def test_permit_history_counts_cover_whole_period(pconn: sqlite3.Connection) -> None:
    active_permit(pconn)
    ready_permit(pconn, valid_from="2026-01-06T08:00:00Z", valid_until="2026-01-06T16:00:00Z")
    ready_permit(
        pconn,
        permit_type="electrical",
        valid_from="2026-01-06T08:00:00Z",
        valid_until="2026-01-06T16:00:00Z",
    )
    history = permits_reports.permit_history(
        pconn, period_start="2026-01-05", period_end="2026-01-06", limit=1
    )
    assert len(history["permits"]) == 1  # type: ignore[arg-type]
    assert history["by_status"] == {"active": 1, "draft": 2}
    assert history["by_type"] == {"hot_work": 2, "electrical": 1}


# -- documents ----------------------------------------------------------


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    sites.create_site(conn, code="NORTH", name="North Cold Store")
    labour.create_worker(conn, code="W-101", name="Ana Ruiz", role="picker")
    yield conn


def approved_document(conn: sqlite3.Connection, **kwargs: object) -> str:
    defaults: dict[str, object] = {
        "title": "Chamber defrost procedure",
        "category": "PROCEDURE",
        "owner": "qa.lead",
        "site_code": "NORTH",
    }
    defaults.update(kwargs)
    created = documents.create_document(conn, **defaults)  # type: ignore[arg-type]
    number = str(created["number"])
    documents.submit_for_review(conn, number)
    documents.approve_document(conn, number, approved_by="ops.manager", effective_date="2026-01-15")
    return number


def test_document_approve_calendar_edge_is_typed(dconn: sqlite3.Connection) -> None:
    created = documents.create_document(dconn, title="SOP", category="PROCEDURE", owner="qa.lead")
    number = str(created["number"])
    documents.submit_for_review(dconn, number)
    with pytest.raises(ValidationError):
        documents.approve_document(dconn, number, approved_by="ops", effective_date="9999-12-31")


def test_document_dispose_method_must_match_policy(dconn: sqlite3.Connection) -> None:
    documents.set_retention_policy(
        dconn, category="PROCEDURE", retention_years=1, disposition_action="archive"
    )
    number = approved_document(dconn)
    documents.make_obsolete(dconn, number, reason="Replaced", on_date="2024-01-01")
    with pytest.raises(StateError, match="archive"):
        documents.dispose_document(
            dconn, number, method="destroy", disposed_by="qa", on_date="2026-01-01"
        )
    disposed = documents.dispose_document(
        dconn, number, method="archive", disposed_by="qa", on_date="2026-01-01"
    )
    assert disposed["disposition_method"] == "archive"


def test_document_dispose_review_policy_blocks_disposition(
    dconn: sqlite3.Connection,
) -> None:
    documents.set_retention_policy(
        dconn, category="PROCEDURE", retention_years=1, disposition_action="review"
    )
    number = approved_document(dconn)
    documents.make_obsolete(dconn, number, reason="Replaced", on_date="2024-01-01")
    with pytest.raises(StateError, match="review"):
        documents.dispose_document(
            dconn, number, method="destroy", disposed_by="qa", on_date="2026-01-01"
        )


def test_document_acknowledge_obsolete_or_departed(dconn: sqlite3.Connection) -> None:
    number = approved_document(dconn)
    documents.require_acknowledgements(dconn, number, worker_codes=["W-101"])
    documents.make_obsolete(dconn, number, reason="Replaced", on_date="2026-02-01")
    with pytest.raises(StateError, match="approved"):
        documents.acknowledge(dconn, number, worker_code="W-101")

    other = approved_document(dconn, title="Forklift checks")
    documents.require_acknowledgements(dconn, other, worker_codes=["W-101"])
    labour.set_worker_status(dconn, "W-101", "left")
    with pytest.raises(StateError, match="left"):
        documents.acknowledge(dconn, other, worker_code="W-101")


def test_document_update_clear_site_and_site_code_conflict(
    dconn: sqlite3.Connection,
) -> None:
    created = documents.create_document(
        dconn, title="SOP", category="PROCEDURE", owner="qa", site_code="NORTH"
    )
    with pytest.raises(ValidationError, match="clear"):
        documents.update_document(dconn, str(created["number"]), site_code="NORTH", clear_site=True)


def test_document_legal_hold_freezes_new_version(dconn: sqlite3.Connection) -> None:
    number = approved_document(dconn)
    documents.place_legal_hold(dconn, number, reason="Customer claim 441")
    with pytest.raises(StateError, match="legal hold"):
        documents.add_version(dconn, number, change_summary="Quiet rewrite")
    documents.release_legal_hold(dconn, number, reason="Claim settled")
    revised = documents.add_version(dconn, number, change_summary="Open revision")
    assert revised["current_version"] == 2


def test_document_ack_report_totals_ignore_outstanding_filter(
    dconn: sqlite3.Connection,
) -> None:
    number = approved_document(dconn)
    documents.require_acknowledgements(dconn, number, worker_codes=["W-101"])
    documents.acknowledge(dconn, number, worker_code="W-101")
    report = documents_reports.acknowledgement_report(dconn, outstanding_only=True)
    assert report["documents"] == []
    assert report["total_required"] == 1
    assert report["total_acknowledged"] == 1


# -- risks --------------------------------------------------------------


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    sites.create_site(conn, code="NORTH", name="North depot")
    yield conn


def assessed_risk(conn: sqlite3.Connection, **kwargs: object) -> str:
    defaults: dict[str, object] = {
        "category": "temperature",
        "title": "Compressor failure",
        "likelihood": 3,
        "impact": 5,
        "owner": "maintenance",
        "site_code": "NORTH",
    }
    defaults.update(kwargs)
    number = str(risks.create_risk(conn, **defaults)["number"])  # type: ignore[arg-type]
    risks.assess_risk(conn, number, likelihood=2, impact=5, reviewer="qa")
    return number


def test_risk_action_on_monitoring_returns_to_treating(
    rconn: sqlite3.Connection,
) -> None:
    number = assessed_risk(rconn)
    action = risks.add_action(
        rconn, number, description="Standby unit", owner="eng", due_date="2027-01-01"
    )
    risks.start_treatment(rconn, number)
    risks.complete_action(rconn, int(action["id"]))
    assert risks.start_monitoring(rconn, number)["status"] == "monitoring"
    risks.add_action(
        rconn, number, description="Second standby", owner="eng", due_date="2027-02-01"
    )
    # An open action on a monitoring risk breaks the workflow gate:
    # monitoring means actions have settled.
    assert risks.get_risk(rconn, number)["status"] == "treating"


def test_risk_action_target_must_improve_residual(rconn: sqlite3.Connection) -> None:
    number = assessed_risk(rconn)  # residual 2x5 = 10
    with pytest.raises(ValidationError, match="target"):
        risks.add_action(
            rconn,
            number,
            description="No-op programme",
            owner="eng",
            due_date="2027-01-01",
            target_likelihood=2,
            target_impact=5,
        )
    with pytest.raises(ValidationError, match="target"):
        risks.add_action(
            rconn,
            number,
            description="Worse programme",
            owner="eng",
            due_date="2027-01-01",
            target_likelihood=5,
            target_impact=5,
        )


def test_risk_assessment_hostile_reviewer_types(rconn: sqlite3.Connection) -> None:
    created = risks.create_risk(
        rconn,
        category="safety",
        title="Forklift blind corner",
        likelihood=2,
        impact=4,
        owner="safety",
        site_code="NORTH",
    )
    number = str(created["number"])
    for hostile in (0, False, []):
        with pytest.raises(ValidationError):
            risks.assess_risk(
                rconn,
                number,
                likelihood=1,
                impact=4,
                reviewer=hostile,  # type: ignore[arg-type]
            )


def test_risk_complete_action_hostile_completed_at(rconn: sqlite3.Connection) -> None:
    number = assessed_risk(rconn)
    action = risks.add_action(
        rconn, number, description="Door seals", owner="eng", due_date="2027-01-01"
    )
    for hostile in HOSTILE_TIMES:
        with pytest.raises(ValidationError):
            risks.complete_action(
                rconn,
                int(action["id"]),
                completed_at=hostile,  # type: ignore[arg-type]
            )


# -- races (already sound; guards) --------------------------------------


def _race(path: str, fn: Any) -> list[str]:
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        conn = db_module.connect(path)
        try:
            barrier.wait(timeout=10)
            fn(conn)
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


def test_double_issue_accept_close_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "permits.db")
    conn = db_module.connect(path)
    try:
        sites.create_site(conn, code="NORTH", name="North")
        chambers.create_chamber(
            conn,
            code="FZ-01",
            name="Freezer 1",
            kind="freezer",
            temp_min_milli=-24_000,
            temp_max_milli=-18_000,
            target_milli=-21_000,
        )
        number, _control_id, isolation_id = ready_permit(conn)
    finally:
        conn.close()
    assert _race(path, lambda c: permits.issue_permit(c, number, at=START)) == [
        "StateError",
        "ok",
    ]
    conn = db_module.connect(path)
    try:
        permits.apply_isolation(conn, number, isolation_id, isolated_by="sam", at=START)
    finally:
        conn.close()
    assert _race(path, lambda c: permits.accept_permit(c, number, at="2026-01-05T09:00:00Z")) == [
        "StateError",
        "ok",
    ]
    assert _race(
        path,
        lambda c: permits.close_permit(
            c,
            number,
            handback_note="Done",
            restore_isolations=True,
            at="2026-01-05T15:00:00Z",
        ),
    ) == ["StateError", "ok"]


def test_double_approve_dispose_ack_race_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "documents.db")
    conn = db_module.connect(path)
    try:
        sites.create_site(conn, code="NORTH", name="North")
        labour.create_worker(conn, code="W-101", name="Ana Ruiz", role="picker")
        documents.set_retention_policy(conn, category="PROCEDURE", retention_years=1)
        created = documents.create_document(
            conn, title="SOP", category="PROCEDURE", owner="qa", site_code="NORTH"
        )
        number = str(created["number"])
        documents.submit_for_review(conn, number)
    finally:
        conn.close()
    assert _race(
        path,
        lambda c: documents.approve_document(
            c, number, approved_by="ops", effective_date="2026-01-15"
        ),
    ) == ["StateError", "ok"]
    conn = db_module.connect(path)
    try:
        documents.require_acknowledgements(conn, number, worker_codes=["W-101"])
    finally:
        conn.close()
    assert _race(path, lambda c: documents.acknowledge(c, number, worker_code="W-101")) == [
        "ConflictError",
        "ok",
    ]
    conn = db_module.connect(path)
    try:
        documents.make_obsolete(conn, number, reason="Replaced", on_date="2024-01-01")
    finally:
        conn.close()
    assert _race(
        path,
        lambda c: documents.dispose_document(
            c, number, method="destroy", disposed_by="qa", on_date="2026-01-01"
        ),
    ) == ["ConflictError", "ok"]
