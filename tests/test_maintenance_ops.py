"""Service tests for downtime, calibration, and maintenance reports."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import maintenance, maintenance_work
from frostline.errors import NotFoundError, StateError, ValidationError
from maintenance_helpers import make_equipment, mconn, seed_sensor

__all__ = ["mconn"]


# -- downtime -------------------------------------------------------------


def test_downtime_log_end_and_list(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    closed = maintenance_work.log_downtime(
        mconn,
        reason="Compressor trip",
        equipment_code="COMP-1",
        started_at="2026-12-25T03:00:00Z",
        ended_at="2026-12-25T04:30:00Z",
    )
    assert closed["chamber_code"] == "FZ-01"
    assert closed["minutes"] == 90
    assert closed["open"] is False
    ongoing = maintenance_work.log_downtime(
        mconn, reason="Door fault", chamber_code="CH-01", started_at="2026-12-26T00:00:00Z"
    )
    assert ongoing["open"] is True
    assert ongoing["equipment_code"] is None
    ended = maintenance_work.end_downtime(mconn, ongoing["id"], ended_at="2026-12-26T02:00:00Z")
    assert ended["minutes"] == 120
    with pytest.raises(StateError, match="already ended"):
        maintenance_work.end_downtime(mconn, ongoing["id"])
    rows = maintenance_work.list_downtime(mconn, chamber_code="FZ-01")
    assert [row["id"] for row in rows] == [closed["id"]]
    assert maintenance_work.list_downtime(mconn, open_only=True) == []


def test_downtime_guards(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    make_equipment(mconn, "DOOR-1", name="Dock door", kind="door")
    order = maintenance_work.create_work_order(mconn, title="Fix", equipment_code="COMP-1")
    with pytest.raises(ValidationError, match="needs an equipment"):
        maintenance_work.log_downtime(mconn, reason="Nowhere")
    with pytest.raises(ValidationError, match="is for equipment"):
        maintenance_work.log_downtime(
            mconn, reason="Mismatch", equipment_code="DOOR-1", work_order_number=order["number"]
        )
    with pytest.raises(ValidationError, match="before the start"):
        maintenance_work.log_downtime(
            mconn,
            reason="Backwards",
            chamber_code="FZ-01",
            started_at="2026-12-26T05:00:00Z",
            ended_at="2026-12-26T04:00:00Z",
        )
    with pytest.raises(ValidationError, match="future"):
        maintenance_work.log_downtime(
            mconn, reason="Tomorrow", chamber_code="FZ-01", started_at="2999-01-01T00:00:00Z"
        )
    with pytest.raises(NotFoundError):
        maintenance_work.end_downtime(mconn, 9999)
    linked = maintenance_work.log_downtime(
        mconn,
        reason="During repair",
        equipment_code="COMP-1",
        work_order_number=order["number"],
        started_at="2026-12-26T01:00:00Z",
        ended_at="2026-12-26T01:20:00Z",
    )
    assert linked["work_order_number"] == order["number"]
    assert linked["minutes"] == 20


# -- calibration ----------------------------------------------------------


def test_calibration_due_and_record(mconn: sqlite3.Connection) -> None:
    seed_sensor(
        mconn,
        "SENS-OLD",
        last_calibrated_at="2026-01-01T00:00:00Z",
        calibration_due_at="2026-07-01T00:00:00Z",
    )
    seed_sensor(mconn, "SENS-NEW")
    seed_sensor(
        mconn,
        "SENS-OK",
        last_calibrated_at="2026-12-01T00:00:00Z",
        calibration_due_at="2027-06-01T00:00:00Z",
    )
    seed_sensor(mconn, "SENS-DEAD", status="retired")
    due = maintenance.list_calibration_due(mconn, within_days=30, as_of="2026-12-26T00:00:00Z")
    codes = [row["code"] for row in due]
    assert "SENS-OK" not in codes
    assert "SENS-DEAD" not in codes
    by_code = {row["code"]: row for row in due}
    assert by_code["SENS-OLD"]["overdue"] is True
    assert by_code["SENS-NEW"]["never_calibrated"] is True
    assert by_code["SENS-OLD"]["calibration_records"] == 0

    recorded = maintenance.record_calibration(
        mconn,
        "SENS-OLD",
        calibrated_at="2026-12-25T09:00:00Z",
        interval_days=180,
        certificate_ref="CAL-88",
        actor="sam",
    )
    assert recorded["certificate_ref"] == "CAL-88"
    assert recorded["calibrated_at"] == "2026-12-25T09:00:00Z"
    assert recorded["due_at"] == "2027-06-23T09:00:00Z"
    sensor = mconn.execute(
        "SELECT last_calibrated_at, calibration_due_at FROM sensors WHERE code = 'SENS-OLD'"
    ).fetchone()
    assert sensor["last_calibrated_at"] == "2026-12-25T09:00:00Z"
    history = mconn.execute(
        "SELECT certificate_ref, calibrated_by FROM maintenance_calibrations"
    ).fetchall()
    assert [(row["certificate_ref"], row["calibrated_by"]) for row in history] == [
        ("CAL-88", "sam")
    ]
    due_after = maintenance.list_calibration_due(
        mconn, within_days=30, as_of="2026-12-26T00:00:00Z"
    )
    assert "SENS-OLD" not in [row["code"] for row in due_after]


def test_calibration_without_stated_due_or_interval_refused(
    mconn: sqlite3.Connection,
) -> None:
    seed_sensor(mconn, "SENS-1")
    with pytest.raises(ValidationError, match="no default calibration interval"):
        maintenance.record_calibration(
            mconn, "SENS-1", calibrated_at="2026-12-25T09:00:00Z", certificate_ref="CAL-1"
        )
    assert mconn.execute("SELECT COUNT(*) FROM maintenance_calibrations").fetchone()[0] == 0
    sensor = mconn.execute(
        "SELECT last_calibrated_at, calibration_due_at FROM sensors WHERE code = 'SENS-1'"
    ).fetchone()
    assert sensor["last_calibrated_at"] == ""
    assert sensor["calibration_due_at"] == ""


def test_calibration_guards(mconn: sqlite3.Connection) -> None:
    seed_sensor(mconn, "SENS-DEAD", status="retired")
    with pytest.raises(NotFoundError):
        maintenance.record_calibration(mconn, "GHOST", interval_days=90)
    with pytest.raises(StateError, match="retired"):
        maintenance.record_calibration(mconn, "SENS-DEAD", interval_days=90)
    seed_sensor(mconn, "SENS-1")
    with pytest.raises(ValidationError, match="after the calibration"):
        maintenance.record_calibration(
            mconn, "SENS-1", calibrated_at="2026-12-25T09:00:00Z", due_at="2026-12-25T09:00:00Z"
        )


# -- reports --------------------------------------------------------------


def test_reports_summary_downtime_and_cost(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    maintenance.create_plan(
        mconn,
        code="P-OLD",
        equipment_code="COMP-1",
        title="Overdue",
        interval_days=30,
        first_due_on="2026-12-01",
    )
    maintenance.create_plan(
        mconn,
        code="P-SOON",
        equipment_code="COMP-1",
        title="Soon",
        interval_days=30,
        first_due_on="2027-01-10",
    )
    urgent = maintenance_work.create_work_order(
        mconn,
        title="Urgent",
        equipment_code="COMP-1",
        priority="urgent",
        scheduled_for="2026-12-01",
    )
    maintenance_work.create_work_order(mconn, title="Routine", priority="low")
    done = maintenance_work.create_work_order(mconn, title="Finished", equipment_code="COMP-1")
    maintenance_work.complete_work_order(
        mconn,
        done["number"],
        cost_cents=5000,
        downtime_minutes=30,
        completed_at="2026-12-20T10:00:00Z",
    )
    general = maintenance_work.create_work_order(mconn, title="General finished")
    maintenance_work.complete_work_order(
        mconn, general["number"], cost_cents=700, completed_at="2026-12-21T10:00:00Z"
    )
    maintenance_work.log_downtime(
        mconn,
        reason="Trip",
        equipment_code="COMP-1",
        started_at="2026-12-25T03:00:00Z",
        ended_at="2026-12-25T04:00:00Z",
    )
    maintenance_work.log_downtime(
        mconn, reason="Still down", chamber_code="CH-01", started_at="2026-12-26T00:00:00Z"
    )
    seed_sensor(mconn, "SENS-OLD", calibration_due_at="2026-07-01T00:00:00Z")

    summary = maintenance_work.maintenance_summary(mconn, as_of="2026-12-26", within_days=30)
    assert summary["plans_overdue"] == 1
    assert summary["plans_due_soon"] == 1
    assert summary["open_work_total"] == 2
    assert summary["open_work_by_priority"] == {"urgent": 1, "low": 1}
    assert summary["open_work_age_buckets"]["0-7"] == 2
    assert summary["overdue_work_orders"] == 1
    assert summary["calibration_overdue"] == 1
    assert summary["open_downtime"] == 1
    assert urgent["number"]

    by_chamber = maintenance_work.downtime_by_chamber(mconn)
    assert by_chamber[0]["chamber_code"] == "FZ-01"
    assert by_chamber[0]["closed_minutes"] == 60
    assert {row["chamber_code"]: row["open_events"] for row in by_chamber}["CH-01"] == 1
    windowed = maintenance_work.downtime_by_chamber(mconn, since="2026-12-26T00:00:00Z")
    assert [row["chamber_code"] for row in windowed] == ["CH-01"]

    costs = maintenance_work.cost_by_equipment(mconn)
    assert [(row["equipment_code"], row["cost_cents"]) for row in costs] == [
        ("COMP-1", 5000),
        ("(none)", 700),
    ]
    assert costs[0]["downtime_minutes"] == 30
    recent = maintenance_work.cost_by_equipment(mconn, since="2026-12-21T00:00:00Z")
    assert [(row["equipment_code"], row["cost_cents"]) for row in recent] == [("(none)", 700)]


def test_audit_trail_records_mutations(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    maintenance.create_plan(
        mconn, code="P-1", equipment_code="COMP-1", title="Service", interval_days=30
    )
    order = maintenance_work.create_work_order(mconn, title="Fix", equipment_code="COMP-1")
    maintenance_work.start_work_order(mconn, order["number"])
    maintenance_work.complete_work_order(mconn, order["number"], cost_cents=100)
    actions = [
        row["action"]
        for row in mconn.execute("SELECT action FROM audit_log ORDER BY id").fetchall()
    ]
    for expected in (
        "equipment.create",
        "plan.create",
        "work.create",
        "work.start",
        "work.complete",
    ):
        assert expected in actions
