"""Service tests for equipment, preventive plans, and work orders."""

from __future__ import annotations

import sqlite3

import pytest

from frostline import maintenance, maintenance_work, sites
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.maintenance_schema import apply_maintenance_schema
from helpers import seed_chamber
from maintenance_helpers import make_equipment, mconn

__all__ = ["mconn"]


# -- schema ---------------------------------------------------------------


def drop_maintenance_tables(conn: sqlite3.Connection) -> None:
    """Simulate a pre-migration-5 database (migration creates the tables)."""
    for table in (
        "maintenance_downtime",
        "maintenance_calibrations",
        "maintenance_work_orders",
        "maintenance_plans",
        "maintenance_equipment",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()


def test_schema_apply_idempotent_and_guard_typed(conn: sqlite3.Connection) -> None:
    drop_maintenance_tables(conn)
    with pytest.raises(DatabaseError):
        maintenance.list_equipment(conn)
    apply_maintenance_schema(conn)
    apply_maintenance_schema(conn)
    assert maintenance.list_equipment(conn) == []


def test_schema_partial_presence_refused(conn: sqlite3.Connection) -> None:
    drop_maintenance_tables(conn)
    conn.execute("CREATE TABLE maintenance_equipment (id INTEGER PRIMARY KEY)")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_maintenance_schema(conn)


# -- equipment ------------------------------------------------------------


def test_equipment_create_get_list(mconn: sqlite3.Connection) -> None:
    created = make_equipment(
        mconn,
        installed_on="2026-01-15",
        warranty_until="2999-01-15",
        manufacturer="FrostCo",
        serial_number="SN-9",
    )
    assert created["code"] == "COMP-1"
    assert created["chamber_code"] == "FZ-01"
    assert created["site_code"] == "NORTH"
    assert created["status"] == "active"
    assert created["under_warranty"] is True
    assert created["open_work_orders"] == 0
    assert created["next_plan_due_on"] is None
    make_equipment(mconn, "DOOR-1", name="Dock door", kind="door", chamber_code="CH-01")
    assert [row["code"] for row in maintenance.list_equipment(mconn)] == ["COMP-1", "DOOR-1"]
    assert [r["code"] for r in maintenance.list_equipment(mconn, kind="door")] == ["DOOR-1"]
    assert [r["code"] for r in maintenance.list_equipment(mconn, chamber_code="fz-01")] == [
        "COMP-1"
    ]
    assert maintenance.get_equipment(mconn, "comp-1")["serial_number"] == "SN-9"


def test_equipment_validation_and_conflicts(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    with pytest.raises(ConflictError):
        make_equipment(mconn)
    with pytest.raises(ValidationError):
        make_equipment(mconn, "X-1", kind="rocket")
    with pytest.raises(NotFoundError):
        make_equipment(mconn, "X-2", chamber_code="NOPE")
    with pytest.raises(NotFoundError):
        make_equipment(mconn, "X-3", site_code="NOPE")
    with pytest.raises(ValidationError, match="warranty"):
        make_equipment(mconn, "X-4", installed_on="2026-06-01", warranty_until="2026-01-01")
    with pytest.raises(ValidationError):
        make_equipment(mconn, "X-5", installed_on="15/01/2026")
    with pytest.raises(NotFoundError):
        maintenance.get_equipment(mconn, "GHOST")


def test_equipment_dead_links_refused(mconn: sqlite3.Connection) -> None:
    seed_chamber(mconn, "OLD-1", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        make_equipment(mconn, "X-1", chamber_code="OLD-1")
    sites.set_site_status(mconn, "NORTH", status="inactive")
    sites.set_site_status(mconn, "NORTH", status="closed")
    with pytest.raises(StateError, match="closed"):
        make_equipment(mconn, "X-2")


def test_equipment_status_lifecycle_and_retire_guards(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    assert (
        maintenance.set_equipment_status(mconn, "COMP-1", status="maintenance")["status"]
        == "maintenance"
    )
    assert (
        maintenance.set_equipment_status(mconn, "COMP-1", status="maintenance")["status"]
        == "maintenance"
    )
    maintenance.create_plan(
        mconn, code="COMP-Q", equipment_code="COMP-1", title="Quarterly service", interval_days=90
    )
    order = maintenance_work.create_work_order(mconn, title="Inspect", equipment_code="COMP-1")
    with pytest.raises(StateError, match="open work order"):
        maintenance.set_equipment_status(mconn, "COMP-1", status="retired")
    maintenance_work.cancel_work_order(mconn, order["number"])
    with pytest.raises(StateError, match="active plan"):
        maintenance.set_equipment_status(mconn, "COMP-1", status="retired")
    maintenance.set_plan_status(mconn, "COMP-Q", status="paused")
    assert (
        maintenance.set_equipment_status(mconn, "COMP-1", status="retired")["status"] == "retired"
    )
    with pytest.raises(StateError, match="retired"):
        maintenance.set_equipment_status(mconn, "COMP-1", status="active")
    with pytest.raises(ValidationError):
        maintenance.set_equipment_status(mconn, "COMP-1", status="broken")


# -- plans ----------------------------------------------------------------


def test_plan_due_derivation_and_completion(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    plan = maintenance.create_plan(
        mconn,
        code="COMP-Q",
        equipment_code="COMP-1",
        title="Quarterly service",
        interval_days=90,
        last_done_on="2026-10-01",
        checklist="Oil, belts",
    )
    assert plan["next_due_on"] == "2026-12-30"
    assert plan["equipment_code"] == "COMP-1"
    explicit = maintenance.create_plan(
        mconn,
        code="COMP-A",
        equipment_code="COMP-1",
        title="Annual overhaul",
        interval_days=365,
        first_due_on="2027-06-01",
    )
    assert explicit["next_due_on"] == "2027-06-01"
    done = maintenance.complete_plan(mconn, "COMP-Q", done_on="2026-12-20")
    assert done["last_done_on"] == "2026-12-20"
    assert done["next_due_on"] == "2027-03-20"
    assert maintenance.get_equipment(mconn, "COMP-1")["next_plan_due_on"] == "2027-03-20"


def test_plan_due_window_and_overdue(mconn: sqlite3.Connection) -> None:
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
    maintenance.create_plan(
        mconn,
        code="P-FAR",
        equipment_code="COMP-1",
        title="Far",
        interval_days=30,
        first_due_on="2027-06-01",
    )
    maintenance.create_plan(
        mconn,
        code="P-PAUSED",
        equipment_code="COMP-1",
        title="Paused",
        interval_days=30,
        first_due_on="2026-12-01",
    )
    maintenance.set_plan_status(mconn, "P-PAUSED", status="paused")
    due = maintenance.due_plans(mconn, within_days=30, as_of="2026-12-26")
    assert [(row["code"], row["overdue"], row["days_until_due"]) for row in due] == [
        ("P-OLD", True, -25),
        ("P-SOON", False, 15),
    ]
    listed = maintenance.list_plans(
        mconn, equipment_code="COMP-1", status="paused", as_of="2026-12-26"
    )
    assert [row["code"] for row in listed] == ["P-PAUSED"]
    assert listed[0]["overdue"] is False


def test_plan_guards(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    maintenance.create_plan(
        mconn,
        code="P-1",
        equipment_code="COMP-1",
        title="Service",
        interval_days=30,
        last_done_on="2026-12-01",
    )
    with pytest.raises(ConflictError):
        maintenance.create_plan(
            mconn, code="P-1", equipment_code="COMP-1", title="Again", interval_days=30
        )
    with pytest.raises(ValidationError):
        maintenance.create_plan(
            mconn, code="P-2", equipment_code="COMP-1", title="Bad", interval_days=0
        )
    with pytest.raises(ValidationError, match="first due"):
        maintenance.create_plan(
            mconn,
            code="P-3",
            equipment_code="COMP-1",
            title="Bad",
            interval_days=30,
            last_done_on="2026-12-10",
            first_due_on="2026-12-10",
        )
    with pytest.raises(ValidationError, match="future"):
        maintenance.complete_plan(mconn, "P-1", done_on="2999-01-01")
    with pytest.raises(ValidationError, match="previous"):
        maintenance.complete_plan(mconn, "P-1", done_on="2026-11-01")
    maintenance.set_plan_status(mconn, "P-1", status="retired")
    with pytest.raises(StateError, match="only active"):
        maintenance.complete_plan(mconn, "P-1", done_on="2026-12-20")
    with pytest.raises(StateError, match="retired"):
        maintenance.set_plan_status(mconn, "P-1", status="active")
    maintenance.set_equipment_status(mconn, "COMP-1", status="retired")
    with pytest.raises(StateError, match="retired"):
        maintenance.create_plan(
            mconn, code="P-9", equipment_code="COMP-1", title="Late", interval_days=30
        )


# -- work orders ----------------------------------------------------------


def test_work_order_lifecycle_and_numbering(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    first = maintenance_work.create_work_order(
        mconn,
        title="Replace gasket",
        equipment_code="COMP-1",
        priority="high",
        assignee="sam",
        scheduled_for="2026-12-20",
    )
    assert first["number"].endswith("-0001")
    assert first["chamber_code"] == "FZ-01"
    assert first["status"] == "open"
    second = maintenance_work.create_work_order(mconn, title="General tidy")
    assert second["number"].endswith("-0002")
    assert second["equipment_code"] is None
    started = maintenance_work.start_work_order(mconn, first["number"], assignee="lee")
    assert started["status"] == "in_progress"
    assert started["assignee"] == "lee"
    assert started["started_at"]
    with pytest.raises(StateError, match="only open"):
        maintenance_work.start_work_order(mconn, first["number"])
    done = maintenance_work.complete_work_order(
        mconn,
        first["number"],
        cost_cents=12500,
        downtime_minutes=45,
        resolution_note="New gasket fitted",
        actor="lee",
    )
    assert done["status"] == "done"
    assert done["cost_cents"] == 12500
    assert done["completed_by"] == "lee"
    with pytest.raises(StateError, match="cannot be completed"):
        maintenance_work.complete_work_order(mconn, first["number"])
    cancelled = maintenance_work.cancel_work_order(mconn, second["number"], reason="Not needed")
    assert cancelled["status"] == "cancelled"
    assert cancelled["resolution_note"] == "Not needed"
    assert maintenance.get_equipment(mconn, "COMP-1")["open_work_orders"] == 0


def test_work_order_from_plan_completes_plan(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    maintenance.create_plan(
        mconn,
        code="COMP-Q",
        equipment_code="COMP-1",
        title="Quarterly service",
        interval_days=90,
        first_due_on="2026-12-26",
    )
    order = maintenance_work.create_work_order(
        mconn, title="Quarterly service", plan_code="COMP-Q", priority="normal"
    )
    assert order["equipment_code"] == "COMP-1"
    assert order["plan_code"] == "COMP-Q"
    maintenance_work.complete_work_order(
        mconn, order["number"], completed_at="2026-12-25T10:00:00Z", complete_plan_too=True
    )
    plan = maintenance.get_plan(mconn, "COMP-Q")
    assert plan["last_done_on"] == "2026-12-25"
    assert plan["next_due_on"] == "2027-03-25"


def test_work_order_guards_and_listing(mconn: sqlite3.Connection) -> None:
    make_equipment(mconn)
    make_equipment(mconn, "DOOR-1", name="Dock door", kind="door")
    maintenance.create_plan(
        mconn, code="COMP-Q", equipment_code="COMP-1", title="Service", interval_days=90
    )
    with pytest.raises(ValidationError, match="belongs to"):
        maintenance_work.create_work_order(
            mconn, title="Wrong asset", plan_code="COMP-Q", equipment_code="DOOR-1"
        )
    with pytest.raises(ValidationError):
        maintenance_work.create_work_order(mconn, title="Bad priority", priority="whenever")
    urgent = maintenance_work.create_work_order(
        mconn,
        title="Urgent fix",
        equipment_code="COMP-1",
        priority="urgent",
        scheduled_for="2026-12-01",
    )
    low = maintenance_work.create_work_order(
        mconn, title="Low fix", equipment_code="COMP-1", priority="low"
    )
    listed = maintenance_work.list_work_orders(mconn, open_only=True, as_of="2026-12-26")
    assert [row["number"] for row in listed] == [urgent["number"], low["number"]]
    assert listed[0]["overdue"] is True
    assert listed[1]["overdue"] is False
    with pytest.raises(ValidationError, match="cost"):
        maintenance_work.complete_work_order(mconn, urgent["number"], cost_cents=-1)
    with pytest.raises(ValidationError, match="future"):
        maintenance_work.complete_work_order(
            mconn, urgent["number"], completed_at="2999-01-01T00:00:00Z"
        )
    maintenance.set_equipment_status(mconn, "DOOR-1", status="retired")
    with pytest.raises(StateError, match="retired"):
        maintenance_work.create_work_order(mconn, title="Too late", equipment_code="DOOR-1")
    with pytest.raises(NotFoundError):
        maintenance_work.get_work_order(mconn, "WO-1999-9999")
