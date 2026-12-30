"""Service tests for the risk register and assessments."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import risks, risks_reports, sites
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.risks_schema import apply_risks_schema
from frostline.timeutil import today_utc
from helpers import seed_chamber

TODAY = today_utc()
DUE_SOON = (TODAY + timedelta(days=3)).isoformat()
DUE_LATER = (TODAY + timedelta(days=10)).isoformat()
PAST = (TODAY - timedelta(days=30)).isoformat()


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_risks_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    sites.create_site(conn, code="SOUTH", name="South depot")
    chamber_id = seed_chamber(conn, "FZ-01")
    north_id = conn.execute("SELECT id FROM sites WHERE code = 'NORTH'").fetchone()["id"]
    conn.execute("UPDATE chambers SET site_id = ? WHERE id = ?", (north_id, chamber_id))
    conn.commit()
    seed_chamber(conn, "FZ-02")
    yield conn


def register(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "category": "temperature",
        "title": "Compressor failure in FZ-01",
        "likelihood": 3,
        "impact": 5,
        "owner": "maintenance",
        "chamber_code": "FZ-01",
        "identified_by": "sam",
    }
    defaults.update(kwargs)
    return risks.create_risk(conn, **defaults)  # type: ignore[arg-type]


def assessed(conn: sqlite3.Connection, number: str) -> dict[str, object]:
    return risks.assess_risk(
        conn, number, likelihood=2, impact=5, reviewer="qa-lead", note="Standby covers it"
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("risk_reviews", "risk_actions", "risk_controls", "risks"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="risk tables are missing"):
        risks.create_risk(
            conn,
            category="safety",
            title="Forklift blind corner",
            likelihood=2,
            impact=4,
            owner="safety",
        )
    apply_risks_schema(conn)
    apply_risks_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE risk_reviews")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_risks_schema(conn)


def test_create_derives_site_and_scores(rconn: sqlite3.Connection) -> None:
    record = register(rconn)
    assert record["number"].startswith("RSK-")  # type: ignore[union-attr]
    assert record["status"] == "identified"
    assert record["site_code"] == "NORTH"
    assert record["chamber_code"] == "FZ-01"
    assert record["inherent_score"] == 15
    assert record["inherent_band"] == "extreme"
    assert record["residual_score"] is None
    assert record["residual_band"] is None
    assert record["effective_score"] == 15
    assert record["next_review_date"] == (TODAY + timedelta(days=90)).isoformat()
    second = register(rconn, title="Door left open", likelihood=4, impact=3)
    assert second["number"] != record["number"]


def test_create_validation_and_site_conflict(rconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="likelihood"):
        register(rconn, likelihood=6)
    with pytest.raises(ValidationError, match="impact"):
        register(rconn, impact=0)
    with pytest.raises(ValidationError, match="likelihood"):
        register(rconn, likelihood=True)
    with pytest.raises(ValidationError, match="category"):
        register(rconn, category="weather")
    with pytest.raises(ValidationError, match="owner"):
        register(rconn, owner="  ")
    with pytest.raises(ValidationError, match="future"):
        register(rconn, identified_on=(TODAY + timedelta(days=1)).isoformat())
    with pytest.raises(ConflictError, match="different site"):
        register(rconn, site_code="SOUTH")
    with pytest.raises(NotFoundError):
        register(rconn, chamber_code="FZ-99")


def test_assessment_and_review_history(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    with pytest.raises(StateError, match="assess it first"):
        risks.review_risk(rconn, number, likelihood=1, impact=5)
    record = assessed(rconn, number)
    assert record["status"] == "assessed"
    assert record["residual_score"] == 10
    assert record["residual_band"] == "high"
    assert record["effective_score"] == 10
    assert record["last_reviewed_on"] == TODAY.isoformat()
    with pytest.raises(StateError, match="already assessed"):
        assessed(rconn, number)
    reviewed = risks.review_risk(
        rconn, number, likelihood=1, impact=5, reviewer="qa-lead", note="Second standby in"
    )
    assert reviewed["residual_score"] == 5
    assert reviewed["status"] == "assessed"
    history = risks.list_reviews(rconn, number)
    assert [entry["kind"] for entry in history] == ["assessment", "review"]
    assert [entry["score"] for entry in history] == [10, 5]
    with pytest.raises(ValidationError, match="precede"):
        risks.review_risk(
            rconn,
            number,
            likelihood=1,
            impact=4,
            reviewed_on=(TODAY - timedelta(days=1)).isoformat(),
        )


def test_controls_lifecycle(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    control = risks.add_control(
        rconn,
        number,
        description="Standby compressor auto-start",
        effectiveness="partial",
        owner="engineering",
    )
    assert control["status"] == "active"
    assert control["risk_number"] == number
    planned = risks.add_control(
        rconn,
        number,
        description="Temperature alarm to duty phone",
        kind="detective",
        status="planned",
    )
    assert risks.get_risk(rconn, number)["active_control_count"] == 1
    retired = risks.retire_control(rconn, int(control["id"]))
    assert retired["status"] == "retired"
    assert risks.retire_control(rconn, int(control["id"]))["status"] == "retired"
    assert [c["id"] for c in risks.list_controls(rconn, number, status="planned")] == [
        planned["id"]
    ]
    with pytest.raises(ValidationError, match="retired"):
        risks.add_control(rconn, number, description="Old alarm", status="retired")
    with pytest.raises(NotFoundError):
        risks.get_control(rconn, 9999)


def test_treatment_workflow_gates(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    with pytest.raises(StateError, match="gain treatment actions"):
        risks.add_action(
            rconn, number, description="Second standby", owner="engineering", due_date=DUE_LATER
        )
    assessed(rconn, number)
    with pytest.raises(StateError, match="no open treatment action"):
        risks.start_treatment(rconn, number)
    action = risks.add_action(
        rconn,
        number,
        description="Second standby unit",
        owner="engineering",
        due_date=DUE_LATER,
        target_likelihood=1,
        target_impact=5,
    )
    assert risks.start_treatment(rconn, number)["status"] == "treating"
    with pytest.raises(StateError, match="still has open"):
        risks.start_monitoring(rconn, number)
    with pytest.raises(StateError, match="still has open"):
        risks.accept_risk(rconn, number, accepted_by="ops", note="Live with it")
    risks.start_action(rconn, int(action["id"]))
    risks.complete_action(rconn, int(action["id"]), completion_note="Installed")
    assert risks.start_monitoring(rconn, number)["status"] == "monitoring"
    closed = risks.close_risk(rconn, number, note="Exposure accepted at monitoring review")
    assert closed["status"] == "closed"
    assert closed["closed_at"]
    with pytest.raises(StateError, match="closed"):
        risks.add_control(rconn, number, description="Late control")
    reopened = risks.reopen_risk(rconn, number, reason="Standby unit decommissioned")
    assert reopened["status"] == "treating"
    assert reopened["closed_at"] == ""


def test_acceptance_and_reopen(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn, likelihood=2, impact=3)["number"])
    risks.assess_risk(rconn, number, likelihood=1, impact=3, reviewer="qa")
    accepted = risks.accept_risk(
        rconn, number, accepted_by="ops-manager", note="Residual score 3, reviewed quarterly"
    )
    assert accepted["status"] == "accepted"
    assert accepted["accepted_by"] == "ops-manager"
    with pytest.raises(StateError, match="gain treatment actions"):
        risks.add_action(
            rconn, number, description="Extra alarm", owner="engineering", due_date=DUE_SOON
        )
    assert risks.close_risk(rconn, number)["status"] == "closed"


def test_action_settlement(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    assessed(rconn, number)
    action = risks.add_action(
        rconn, number, description="Door seal programme", owner="maintenance", due_date=DUE_SOON
    )
    with pytest.raises(ValidationError, match="together"):
        risks.add_action(
            rconn,
            number,
            description="Half target",
            owner="maintenance",
            due_date=DUE_SOON,
            target_likelihood=1,
        )
    cancelled = risks.cancel_action(rconn, int(action["id"]), reason="Superseded by refit")
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError, match="cannot complete"):
        risks.complete_action(rconn, int(action["id"]))
    with pytest.raises(ValidationError, match="cancel reason"):
        risks.cancel_action(rconn, int(action["id"]), reason="")


def test_list_filters_and_bands(rconn: sqlite3.Connection) -> None:
    hot = str(register(rconn)["number"])
    register(
        rconn,
        title="Pallet racking strike",
        category="safety",
        likelihood=2,
        impact=4,
        owner="safety",
        chamber_code=None,
        site_code="SOUTH",
    )
    assessed(rconn, hot)
    rows = risks.list_risks(rconn)
    assert rows[0]["number"] == hot  # residual 10 beats inherent 8
    assert [r["number"] for r in risks.list_risks(rconn, band="high")] == [hot]
    assert len(risks.list_risks(rconn, min_score=8)) == 2
    assert len(risks.list_risks(rconn, owner="safety")) == 1
    assert len(risks.list_risks(rconn, site_code="SOUTH")) == 1
    assert len(risks.list_risks(rconn, search="racking")) == 1
    assert risks.score_band(4) == "low"
    assert risks.score_band(5) == "medium"
    assert risks.score_band(14) == "high"
    assert risks.score_band(15) == "extreme"


def test_owner_and_review_interval(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn, identified_on=PAST)["number"])
    assert risks.reassign_owner(rconn, number, owner="engineering")["owner"] == "engineering"
    record = risks.set_review_interval(rconn, number, days=10)
    assert record["next_review_date"] == (TODAY - timedelta(days=20)).isoformat()
    overdue = risks_reports.overdue_reviews(rconn)
    assert overdue["overdue_count"] == 1
    assert overdue["risks"][0]["days_overdue"] == 20
    with pytest.raises(ValidationError, match="review interval"):
        risks.set_review_interval(rconn, number, days=0)


def test_heat_map_report(rconn: sqlite3.Connection) -> None:
    hot = str(register(rconn)["number"])
    register(
        rconn,
        title="Pallet racking strike",
        category="safety",
        likelihood=2,
        impact=4,
        owner="safety",
        chamber_code=None,
    )
    closed = str(
        register(
            rconn,
            title="Old alarm gap",
            category="quality",
            likelihood=1,
            impact=2,
            owner="qa",
            chamber_code=None,
        )["number"]
    )
    risks.assess_risk(rconn, closed, likelihood=1, impact=1)
    risks.accept_risk(rconn, closed, accepted_by="qa", note="Negligible")
    risks.close_risk(rconn, closed)
    assessed(rconn, hot)
    report = risks_reports.heat_map(rconn)
    assert report["total"] == 2  # closed excluded
    assert report["unassessed_count"] == 1
    assert report["by_band"] == {"low": 0, "medium": 1, "high": 1, "extreme": 0}
    assert report["by_category"]["temperature"] == 1
    assert report["by_status"]["assessed"] == 1
    matrix = {row["likelihood"]: row for row in report["matrix"]}
    assert matrix[2]["impact_5"] == 1  # residual factors
    assert matrix[2]["impact_4"] == 1  # unassessed inherent factors
    inherent = {row["likelihood"]: row for row in report["inherent_matrix"]}
    assert inherent[3]["impact_5"] == 1
    assert risks_reports.heat_map(rconn, include_closed=True)["total"] == 3
    assert risks_reports.heat_map(rconn, category="safety")["total"] == 1


def test_overdue_actions_and_top_risks(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    assessed(rconn, number)
    risks.add_action(
        rconn,
        number,
        description="Second standby unit",
        owner="engineering",
        due_date=(TODAY - timedelta(days=5)).isoformat(),
    )
    risks.add_action(
        rconn, number, description="Alarm upgrade", owner="engineering", due_date=DUE_LATER
    )
    report = risks_reports.overdue_actions(rconn)
    assert report["overdue_count"] == 1
    assert report["actions"][0]["days_overdue"] == 5
    assert report["actions"][0]["risk_number"] == number
    assert risks_reports.overdue_actions(rconn, owner="maintenance")["overdue_count"] == 0
    top = risks_reports.top_risks(rconn, limit=1)
    assert top["risks"][0]["number"] == number
    assert top["risks"][0]["open_action_count"] == 2


def test_audit_trail(rconn: sqlite3.Connection) -> None:
    number = str(register(rconn)["number"])
    assessed(rconn, number)
    rows = rconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'risk' AND entity_id = ? ORDER BY id",
        (number,),
    ).fetchall()
    assert [row["action"] for row in rows] == ["risk.create", "risk.assessment"]
