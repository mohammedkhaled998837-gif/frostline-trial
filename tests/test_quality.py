"""Service tests for HACCP checklists, inspections, NCRs, and actions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import quality, quality_actions
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.quality_schema import apply_quality_schema
from helpers import seed_chamber, seed_customer, seed_lot, seed_product


@pytest.fixture()
def qconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_quality_schema(conn)
    seed_chamber(conn, "FZ-01")
    yield conn


def make_checklist(conn: sqlite3.Connection) -> dict:
    return quality.create_checklist(
        conn,
        code="DAILY-PROBE",
        name="Daily probe checks",
        items=[
            {
                "prompt": "Freezer air temperature",
                "check_type": "numeric",
                "min_milli": -25_000,
                "max_milli": -18_000,
                "unit": "C",
                "severity_on_fail": "critical",
            },
            {"prompt": "Door seal intact", "severity_on_fail": "major"},
            {"prompt": "Floor dry", "required": False, "severity_on_fail": "minor"},
        ],
        actor="sam",
    )


def schedule(conn: sqlite3.Connection, date: str = "2026-12-26") -> dict:
    return quality.schedule_inspection(
        conn,
        checklist_code="DAILY-PROBE",
        scheduled_for=date,
        chamber_code="FZ-01",
        assigned_to="sam",
        actor="sam",
    )


def test_schema_apply_is_idempotent_and_guard_is_typed(conn: sqlite3.Connection) -> None:
    # Migration 3 creates the quality tables on a fresh database; drop
    # them to simulate a pre-migration database and prove the guard.
    for table in (
        "quality_corrective_actions",
        "quality_nonconformances",
        "quality_inspection_results",
        "quality_inspections",
        "quality_checklist_items",
        "quality_checklists",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    with pytest.raises(DatabaseError):
        quality.list_checklists(conn)
    apply_quality_schema(conn)
    apply_quality_schema(conn)
    assert quality.list_checklists(conn) == []


def test_create_checklist_with_items_and_duplicate_code(qconn: sqlite3.Connection) -> None:
    created = make_checklist(qconn)
    assert created["code"] == "DAILY-PROBE"
    assert [item["position"] for item in created["items"]] == [1, 2, 3]
    assert created["items"][0]["min_milli"] == -25_000
    with pytest.raises(ConflictError):
        make_checklist(qconn)
    listed = quality.list_checklists(qconn)
    assert listed[0]["item_count"] == 3


@pytest.mark.parametrize(
    "item",
    [
        {"prompt": "x", "check_type": "numeric"},
        {"prompt": "x", "check_type": "numeric", "min_milli": 5, "max_milli": 1},
        {"prompt": "x", "check_type": "boolean", "max_milli": 1},
        {"prompt": "x", "check_type": "numeric", "min_milli": 1.5},
        {"prompt": "x", "severity_on_fail": "huge"},
        {"prompt": "", "check_type": "boolean"},
    ],
)
def test_invalid_items_rejected(qconn: sqlite3.Connection, item: dict) -> None:
    with pytest.raises(ValidationError):
        quality.create_checklist(qconn, code="BAD", name="Bad", items=[item])


def test_add_item_and_retire_blocks_scheduling(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    updated = quality.add_checklist_item(
        qconn,
        "daily-probe",
        prompt="Sanitizer concentration",
        severity_on_fail="major",
        check_type="numeric",
        min_milli=200_000,
        max_milli=400_000,
        unit="ppm",
    )
    assert updated["items"][-1]["position"] == 4
    quality.retire_checklist(qconn, "DAILY-PROBE")
    with pytest.raises(StateError):
        quality.add_checklist_item(qconn, "DAILY-PROBE", prompt="late", severity_on_fail="minor")
    with pytest.raises(StateError):
        schedule(qconn)
    with pytest.raises(StateError):
        quality.retire_checklist(qconn, "DAILY-PROBE")


def test_schedule_requires_one_target(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    with pytest.raises(ValidationError):
        quality.schedule_inspection(qconn, checklist_code="DAILY-PROBE", scheduled_for="2026-12-26")
    with pytest.raises(ValidationError):
        quality.schedule_inspection(
            qconn,
            checklist_code="DAILY-PROBE",
            scheduled_for="2026-12-26",
            chamber_code="FZ-01",
            area="Dock",
        )
    with pytest.raises(NotFoundError):
        quality.schedule_inspection(
            qconn, checklist_code="DAILY-PROBE", scheduled_for="2026-12-26", chamber_code="NOPE"
        )
    area_run = quality.schedule_inspection(
        qconn, checklist_code="DAILY-PROBE", scheduled_for="2026-12-26", area="Receiving dock"
    )
    assert area_run["area"] == "Receiving dock"
    assert area_run["chamber_code"] == ""


def test_recurring_schedule_and_due_overdue(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    series = quality.schedule_recurring_inspections(
        qconn,
        checklist_code="DAILY-PROBE",
        first_date="2026-12-20",
        interval_days=2,
        occurrences=3,
        chamber_code="FZ-01",
    )
    assert [entry["scheduled_for"] for entry in series] == [
        "2026-12-20",
        "2026-12-22",
        "2026-12-24",
    ]
    due = quality.due_inspections(qconn, within_days=0, as_of="2026-12-23")
    assert [entry["scheduled_for"] for entry in due] == ["2026-12-20", "2026-12-22"]
    assert all(entry["overdue"] for entry in due)
    assert due[0]["days_overdue"] == 3
    overdue = quality.list_inspections(qconn, overdue_as_of="2026-12-23")
    assert len(overdue) == 2
    with pytest.raises(ValidationError):
        quality.schedule_recurring_inspections(
            qconn,
            checklist_code="DAILY-PROBE",
            first_date="2026-12-20",
            interval_days=1,
            occurrences=99,
            chamber_code="FZ-01",
        )


def test_numeric_judging_and_contradiction_rejected(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    inspection = schedule(qconn)
    recorded = quality_actions.record_result(
        qconn, inspection["id"], item_position=1, measured_milli=-19_500, actor="sam"
    )
    assert recorded["status"] == "in_progress"
    assert recorded["results"][0]["outcome"] == "pass"
    # Correcting the reading re-judges it.
    corrected = quality_actions.record_result(
        qconn, inspection["id"], item_position=1, measured_milli=-10_000, actor="sam"
    )
    assert corrected["results"][0]["outcome"] == "fail"
    with pytest.raises(ValidationError):
        quality_actions.record_result(
            qconn, inspection["id"], item_position=1, measured_milli=-19_500, outcome="fail"
        )
    with pytest.raises(ValidationError):
        quality_actions.record_result(qconn, inspection["id"], item_position=1)
    with pytest.raises(ValidationError):
        quality_actions.record_result(qconn, inspection["id"], item_position=2, measured_milli=1)
    with pytest.raises(ValidationError):
        quality_actions.record_result(qconn, inspection["id"], item_position=2, outcome="na")
    na = quality_actions.record_result(qconn, inspection["id"], item_position=3, outcome="na")
    assert na["unanswered_required"] == [2]
    with pytest.raises(NotFoundError):
        quality_actions.record_result(qconn, inspection["id"], item_position=9, outcome="pass")


def test_complete_requires_required_and_raises_ncrs(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    customer_id = seed_customer(qconn)
    product_id = seed_product(qconn, customer_id)
    lot_id = seed_lot(qconn, product_id, "LOT-9")
    inspection = schedule(qconn)
    quality_actions.record_result(
        qconn,
        inspection["id"],
        item_position=1,
        measured_milli=-10_000,
        lot_reference="LOT-9",
        actor="sam",
    )
    with pytest.raises(StateError):
        quality_actions.complete_inspection(qconn, inspection["id"], actor="sam")
    quality_actions.record_result(
        qconn,
        inspection["id"],
        item_position=2,
        outcome="fail",
        observed="gasket torn",
        actor="sam",
    )
    completed = quality_actions.complete_inspection(qconn, inspection["id"], actor="sam")
    assert completed["status"] == "completed"
    assert completed["result"] == "fail"
    assert len(completed["raised_ncr_ids"]) == 2
    ncrs = quality.list_nonconformances(qconn, status="open")
    assert [ncr["severity"] for ncr in ncrs] == ["critical", "major"]
    assert ncrs[0]["lot_id"] == lot_id
    assert ncrs[0]["chamber_code"] == "FZ-01"
    assert ncrs[0]["number"].startswith("NCR-")
    assert ncrs[0]["number"] != ncrs[1]["number"]
    with pytest.raises(StateError):
        quality_actions.complete_inspection(qconn, inspection["id"])
    with pytest.raises(StateError):
        quality_actions.record_result(qconn, inspection["id"], item_position=3, outcome="pass")


def test_passing_inspection_raises_nothing(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    inspection = schedule(qconn)
    quality_actions.start_inspection(qconn, inspection["id"], actor="sam")
    with pytest.raises(StateError):
        quality_actions.start_inspection(qconn, inspection["id"])
    quality_actions.record_result(qconn, inspection["id"], item_position=1, measured_milli=-20_000)
    quality_actions.record_result(qconn, inspection["id"], item_position=2, outcome="pass")
    completed = quality_actions.complete_inspection(qconn, inspection["id"])
    assert completed["result"] == "pass"
    assert completed["raised_ncr_ids"] == []


def test_cancel_inspection(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    inspection = schedule(qconn)
    cancelled = quality_actions.cancel_inspection(qconn, inspection["id"], note="chamber empty")
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError):
        quality_actions.cancel_inspection(qconn, inspection["id"])


def test_manual_ncr_with_excursion_link(qconn: sqlite3.Connection) -> None:
    chamber_id = qconn.execute("SELECT id FROM chambers WHERE code = 'FZ-01'").fetchone()[0]
    cursor = qconn.execute(
        "INSERT INTO sensors (chamber_id, code, created_at) VALUES (?, 'S-1', "
        "'2026-12-26T00:00:00Z')",
        (chamber_id,),
    )
    sensor_id = int(cursor.lastrowid or 0)
    cursor = qconn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, peak_milli, direction, "
        "severity) VALUES (?, ?, '2026-12-26T01:00:00Z', -9000, 'above', 'major')",
        (chamber_id, sensor_id),
    )
    excursion_id = int(cursor.lastrowid or 0)
    qconn.commit()
    ncr = quality_actions.raise_nonconformance(
        qconn, title="Excursion follow-up", severity="major", excursion_id=excursion_id, actor="qa"
    )
    assert ncr["source"] == "excursion"
    assert ncr["chamber_id"] == chamber_id
    with pytest.raises(NotFoundError):
        quality_actions.raise_nonconformance(qconn, title="x", severity="minor", excursion_id=999)


def test_ncr_and_action_lifecycle(qconn: sqlite3.Connection) -> None:
    ncr = quality_actions.raise_nonconformance(
        qconn, title="Torn gasket", severity="major", chamber_code="FZ-01", actor="qa"
    )
    contained = quality_actions.contain_nonconformance(
        qconn, ncr["id"], note="stock moved to FZ-02", actor="sam"
    )
    assert contained["status"] == "contained"
    action = quality_actions.add_corrective_action(
        qconn, ncr["id"], title="Replace gasket", owner="sam", due_date="2026-12-20"
    )
    with pytest.raises(StateError):
        quality_actions.void_nonconformance(qconn, ncr["id"], reason="oops")
    with pytest.raises(StateError):
        quality_actions.close_nonconformance(qconn, ncr["id"], note="done")
    with pytest.raises(StateError):
        quality_actions.verify_corrective_action(qconn, action["id"], note="ok", actor="qa")
    quality_actions.start_corrective_action(qconn, action["id"], actor="sam")
    done = quality_actions.complete_corrective_action(
        qconn, action["id"], note="gasket replaced", actor="sam"
    )
    assert done["status"] == "awaiting_verification"
    with pytest.raises(ValidationError):
        quality_actions.verify_corrective_action(
            qconn, action["id"], note="looks fine", actor="sam"
        )
    rejected = quality_actions.reject_corrective_action(
        qconn, action["id"], note="still leaking at corner", actor="qa"
    )
    assert rejected["status"] == "in_progress"
    quality_actions.complete_corrective_action(
        qconn, action["id"], note="reseated corner", actor="sam"
    )
    verified = quality_actions.verify_corrective_action(
        qconn, action["id"], note="seal holds", actor="qa"
    )
    assert verified["status"] == "closed"
    assert verified["verified_by"] == "qa"
    closed = quality_actions.close_nonconformance(
        qconn, ncr["id"], note="verified fixed", actor="qa"
    )
    assert closed["status"] == "closed"
    with pytest.raises(StateError):
        quality_actions.add_corrective_action(
            qconn, ncr["id"], title="late", owner="sam", due_date="2026-12-30"
        )


def test_void_and_cancel_paths(qconn: sqlite3.Connection) -> None:
    ncr = quality_actions.raise_nonconformance(qconn, title="Duplicate entry", severity="minor")
    voided = quality_actions.void_nonconformance(qconn, ncr["id"], reason="entered twice")
    assert voided["status"] == "void"
    other = quality_actions.raise_nonconformance(qconn, title="Real one", severity="major")
    action = quality_actions.add_corrective_action(
        qconn, other["id"], title="Investigate", owner="sam", due_date="2026-12-30"
    )
    cancelled = quality_actions.cancel_corrective_action(qconn, action["id"], reason="superseded")
    assert cancelled["status"] == "cancelled"
    closed = quality_actions.close_nonconformance(qconn, other["id"], note="no action needed")
    assert closed["status"] == "closed"


def test_quality_summary(qconn: sqlite3.Connection) -> None:
    make_checklist(qconn)
    passing = schedule(qconn, "2026-12-20")
    quality_actions.record_result(qconn, passing["id"], item_position=1, measured_milli=-20_000)
    quality_actions.record_result(qconn, passing["id"], item_position=2, outcome="pass")
    quality_actions.complete_inspection(qconn, passing["id"])
    failing = schedule(qconn, "2026-12-21")
    quality_actions.record_result(qconn, failing["id"], item_position=1, measured_milli=-5_000)
    quality_actions.record_result(qconn, failing["id"], item_position=2, outcome="pass")
    quality_actions.complete_inspection(qconn, failing["id"])
    schedule(qconn, "2026-12-22")  # left open, will be overdue
    ncr = quality.list_nonconformances(qconn, status="open")[0]
    quality_actions.add_corrective_action(
        qconn, ncr["id"], title="Fix probe", owner="sam", due_date="2026-12-23"
    )
    summary = quality.quality_summary(qconn, as_of="2026-12-26")
    assert summary["open_nonconformances"] == 1
    assert summary["open_by_severity"]["critical"] == 1
    assert len(summary["overdue_inspections"]) == 1
    assert len(summary["overdue_actions"]) == 1
    rates = {row["checklist_code"]: row for row in summary["checklist_pass_rates"]}
    assert rates["DAILY-PROBE"]["completed"] == 2
    assert rates["DAILY-PROBE"]["pass_rate_percent"] == 50.0
    assert summary["item_outcomes"] == {"pass": 3, "fail": 1, "na": 0}
