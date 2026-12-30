"""Service tests for incident management and CAPA."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import incidents, incidents_reports, sites
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.incidents_schema import apply_incidents_schema
from frostline.timeutil import today_utc
from helpers import seed_chamber

TODAY = today_utc()
DUE_SOON = (TODAY + timedelta(days=3)).isoformat()
DUE_LATER = (TODAY + timedelta(days=10)).isoformat()


@pytest.fixture()
def iconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_incidents_schema(conn)
    sites.create_site(conn, code="NORTH", name="North depot")
    sites.create_site(conn, code="SOUTH", name="South depot")
    chamber_id = seed_chamber(conn, "FZ-01")
    north_id = conn.execute("SELECT id FROM sites WHERE code = 'NORTH'").fetchone()["id"]
    conn.execute("UPDATE chambers SET site_id = ? WHERE id = ?", (north_id, chamber_id))
    conn.commit()
    seed_chamber(conn, "FZ-02")
    yield conn


def report(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "category": "temperature",
        "title": "Freezer FZ-01 warmed to -9C",
        "severity": "high",
        "chamber_code": "FZ-01",
        "reported_by": "sam",
        "containment": "Stock moved to FZ-02",
    }
    defaults.update(kwargs)
    return incidents.create_incident(conn, **defaults)  # type: ignore[arg-type]


def settled(conn: sqlite3.Connection, number: str) -> int:
    incidents.record_root_cause(conn, number, root_cause="Door seal torn")
    action = incidents.add_action(
        conn,
        number,
        kind="corrective",
        description="Replace door seal",
        owner="maintenance",
        due_date=DUE_SOON,
    )
    incidents.complete_action(conn, int(action["id"]), completion_note="Seal replaced")
    incidents.mark_awaiting_verification(conn, number)
    return int(action["id"])


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("incident_actions", "incident_timeline", "incidents"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="incident tables are missing"):
        incidents.create_incident(conn, category="safety", title="Forklift near miss")
    apply_incidents_schema(conn)
    apply_incidents_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE incident_actions")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_incidents_schema(conn)


def test_create_derives_site_and_records_timeline(iconn: sqlite3.Connection) -> None:
    record = report(iconn, excursion_ref="EXC-1042")
    assert str(record["number"]).startswith("INC-")
    assert record["status"] == "open"
    assert record["site_code"] == "NORTH"  # derived from the chamber
    assert record["chamber_code"] == "FZ-01"
    assert record["excursion_ref"] == "EXC-1042"
    kinds = [entry["kind"] for entry in record["timeline"]]  # type: ignore[union-attr]
    assert kinds == ["status", "containment"]
    second = report(iconn, title="Second incident", chamber_code="FZ-02")
    assert second["site_code"] is None  # unassigned chamber, no site named
    assert second["number"] != record["number"]


def test_create_rejects_mismatched_site_and_bad_input(iconn: sqlite3.Connection) -> None:
    with pytest.raises(ConflictError, match="different site"):
        report(iconn, site_code="SOUTH")
    with pytest.raises(ValidationError, match="category"):
        report(iconn, category="weather")
    with pytest.raises(ValidationError, match="severity"):
        report(iconn, severity="severe")
    with pytest.raises(ValidationError, match="title"):
        report(iconn, title="  ")
    with pytest.raises(NotFoundError):
        report(iconn, chamber_code="NOPE")
    with pytest.raises(ValidationError, match="occurred at"):
        report(
            iconn,
            occurred_at="2026-12-26T10:00:00Z",
            reported_at="2026-12-26T09:00:00Z",
        )
    with pytest.raises(ValidationError, match="future"):
        report(iconn, occurred_at="2999-01-01T00:00:00Z")
    with pytest.raises(ValidationError, match="timestamp"):
        report(iconn, occurred_at=123)  # type: ignore[arg-type]


def test_full_capa_lifecycle_to_closure(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    incidents.start_investigation(iconn, number)
    with pytest.raises(StateError, match="cannot start investigation"):
        incidents.start_investigation(iconn, number)
    incidents.add_timeline_entry(iconn, number, body="Alarm log pulled", author="qa")
    settled(iconn, number)
    with pytest.raises(StateError, match="no passed effectiveness"):
        incidents.close_incident(iconn, number)
    checked = incidents.record_effectiveness(
        iconn,
        number,
        result="pass",
        checked_by="qa-lead",
        note="Seven days in band",
    )
    assert checked["effectiveness_result"] == "pass"
    closed = incidents.close_incident(iconn, number, closure_note="Verified with QA")
    assert closed["status"] == "closed"
    assert closed["closed_at"]
    with pytest.raises(StateError, match="cannot take new actions"):
        incidents.add_action(
            iconn,
            number,
            kind="preventive",
            description="Late idea",
            owner="qa",
            due_date=DUE_LATER,
        )
    # Late evidence still lands on the closed record.
    noted = incidents.add_timeline_entry(iconn, number, body="Insurer copied")
    assert noted["timeline"][-1]["body"] == "Insurer copied"  # type: ignore[index]


def test_verification_gate(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    with pytest.raises(StateError, match="no root cause"):
        incidents.mark_awaiting_verification(iconn, number)
    incidents.record_root_cause(iconn, number, root_cause="Seal torn")
    with pytest.raises(StateError, match="no completed action"):
        incidents.mark_awaiting_verification(iconn, number)
    action = incidents.add_action(
        iconn,
        number,
        kind="corrective",
        description="Replace seal",
        owner="maintenance",
        due_date=DUE_SOON,
    )
    with pytest.raises(StateError, match="open action"):
        incidents.mark_awaiting_verification(iconn, number)
    incidents.cancel_action(iconn, int(action["id"]), reason="Duplicate of WO-9")
    with pytest.raises(StateError, match="no completed action"):
        incidents.mark_awaiting_verification(iconn, number)
    with pytest.raises(StateError, match="effectiveness"):
        incidents.record_effectiveness(iconn, number, result="pass")


def test_failed_effectiveness_reopens(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    settled(iconn, number)
    failed = incidents.record_effectiveness(
        iconn, number, result="fail", note="Chamber drifted again on day 3"
    )
    assert failed["status"] == "investigating"
    assert failed["effectiveness_result"] == "fail"
    extra = incidents.add_action(
        iconn,
        number,
        kind="preventive",
        description="Weekly seal inspection",
        owner="qa",
        due_date=DUE_LATER,
    )
    incidents.start_action(iconn, int(extra["id"]))
    incidents.complete_action(iconn, int(extra["id"]))
    incidents.mark_awaiting_verification(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    assert incidents.close_incident(iconn, number)["status"] == "closed"


def test_cancel_incident_cancels_open_actions(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    action = incidents.add_action(
        iconn,
        number,
        kind="corrective",
        description="Inspect seal",
        owner="maintenance",
        due_date=DUE_SOON,
    )
    cancelled = incidents.cancel_incident(iconn, number, reason="Duplicate report")
    assert cancelled["status"] == "cancelled"
    assert cancelled["actions"][0]["status"] == "cancelled"  # type: ignore[index]
    with pytest.raises(StateError, match="cannot complete"):
        incidents.complete_action(iconn, int(action["id"]))
    with pytest.raises(ValidationError, match="cancel reason"):
        incidents.cancel_incident(iconn, number, reason="")


def test_link_references_and_list_filters(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    linked = incidents.link_references(
        iconn, number, claim_ref="CLM-2026-0042", work_order_ref="WO-2026-0117"
    )
    assert linked["claim_ref"] == "CLM-2026-0042"
    cleared = incidents.link_references(iconn, number, claim_ref="")
    assert cleared["claim_ref"] == ""
    assert cleared["work_order_ref"] == "WO-2026-0117"  # untouched
    with pytest.raises(ValidationError, match="at least one reference"):
        incidents.link_references(iconn, number)
    report(
        iconn, category="safety", severity="low", title="Wet floor by dock 3", chamber_code="FZ-02"
    )
    assert len(incidents.list_incidents(iconn)) == 2
    assert len(incidents.list_incidents(iconn, category="safety")) == 1
    assert len(incidents.list_incidents(iconn, severity="high", site_code="NORTH")) == 1
    assert len(incidents.list_incidents(iconn, search="wet floor")) == 1
    assert incidents.list_incidents(iconn, status="closed") == []


def test_overdue_actions_report(iconn: sqlite3.Connection) -> None:
    critical = str(report(iconn, severity="critical", title="Ammonia leak")["number"])
    minor = str(
        report(iconn, severity="low", title="Label printer jam", chamber_code="FZ-02")["number"]
    )
    incidents.add_action(
        iconn,
        critical,
        kind="corrective",
        description="Replace valve",
        owner="maintenance",
        due_date=(TODAY - timedelta(days=2)).isoformat(),
    )
    incidents.add_action(
        iconn,
        minor,
        kind="preventive",
        description="Clean print head",
        owner="ops",
        due_date=(TODAY - timedelta(days=9)).isoformat(),
    )
    incidents.add_action(
        iconn,
        minor,
        kind="corrective",
        description="Due today, not overdue",
        owner="ops",
        due_date=TODAY.isoformat(),
    )
    done = incidents.add_action(
        iconn,
        minor,
        kind="corrective",
        description="Already finished",
        owner="ops",
        due_date=(TODAY - timedelta(days=5)).isoformat(),
    )
    incidents.complete_action(iconn, int(done["id"]))
    report_rows = incidents_reports.overdue_actions(iconn)
    assert report_rows["overdue_count"] == 2
    first, second = report_rows["actions"]
    assert first["incident_number"] == critical  # severity beats age
    assert first["days_overdue"] == 2
    assert second["days_overdue"] == 9
    by_owner = incidents_reports.overdue_actions(iconn, owner="ops")
    assert by_owner["overdue_count"] == 1
    earlier = incidents_reports.overdue_actions(
        iconn, as_of=(TODAY - timedelta(days=3)).isoformat()
    )
    assert earlier["overdue_count"] == 1  # only the 9-day one was due then


def test_incident_stats(iconn: sqlite3.Connection) -> None:
    number = str(report(iconn)["number"])
    settled(iconn, number)
    incidents.record_effectiveness(iconn, number, result="pass")
    incidents.close_incident(iconn, number)
    report(
        iconn,
        category="safety",
        severity="critical",
        title="Forklift near miss",
        chamber_code="FZ-02",
    )
    stats = incidents_reports.incident_stats(
        iconn,
        period_start=(TODAY - timedelta(days=1)).isoformat(),
        period_end=TODAY.isoformat(),
    )
    assert stats["total"] == 2
    assert stats["by_category"]["temperature"] == 1
    assert stats["by_category"]["safety"] == 1
    assert stats["by_category"]["security"] == 0
    assert stats["by_severity"]["critical"] == 1
    assert stats["by_status"]["closed"] == 1
    assert stats["by_status"]["open"] == 1
    assert stats["avg_days_to_close"] == 0
    empty = incidents_reports.incident_stats(
        iconn, period_start="2020-01-01", period_end="2020-01-31"
    )
    assert empty["total"] == 0
    assert empty["avg_days_to_close"] is None
    with pytest.raises(ValidationError, match="period end"):
        incidents_reports.incident_stats(
            iconn,
            period_start=TODAY.isoformat(),
            period_end=(TODAY - timedelta(days=1)).isoformat(),
        )
