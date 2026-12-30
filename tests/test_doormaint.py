"""Service tests for planned dock door maintenance windows."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, doormaint, sites
from frostline.dock_schema import apply_dock_schema
from frostline.doormaint_schema import apply_doormaint_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

DAY = "2026-12-28"


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    apply_doormaint_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    yield conn


def _window(
    conn: sqlite3.Connection,
    *,
    door: str = "DOCK-1",
    start: str = f"{DAY}T06:00:00Z",
    end: str = f"{DAY}T18:00:00Z",
    work: str = "Leveller  overhaul",
    **kwargs: object,
) -> dict:
    return doormaint.create_window(
        conn,
        door,
        start,
        end,
        work,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS dock_door_maintenance_windows")
    conn.commit()
    with pytest.raises(DatabaseError, match="maintenance window table is missing"):
        doormaint.create_window(conn, "DOCK-1", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z", "Work")
    # Booking-side refusal tolerates the missing table.
    doormaint.refuse_if_under_maintenance(conn, "DOCK-1", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z")
    apply_doormaint_schema(conn)
    apply_doormaint_schema(conn)  # second apply is a no-op
    apply_dock_schema(conn)
    dock.create_door(conn, code="DOCK-9", kind="both")
    created = doormaint.create_window(
        conn, "dock-9", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z", "Work"
    )
    assert created["door_code"] == "DOCK-9"


def test_create_canonicalises_and_audits(mconn: sqlite3.Connection) -> None:
    created = _window(
        mconn,
        start=f"{DAY}T08:00:00+02:00",
        contractor="Doorworks  Ltd",
        work_order="wo-1042",
    )
    assert created["door_code"] == "DOCK-1"
    assert created["starts_at"] == f"{DAY}T06:00:00Z"
    assert created["work"] == "Leveller overhaul"
    assert created["contractor"] == "Doorworks Ltd"
    assert created["work_order"] == "WO-1042"
    assert created["status"] == "scheduled"
    assert created["appointment_conflicts"] == []
    audit = mconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'dock_door_maintenance'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("door_maintenance.created", f"DOCK-1/{created['id']}")
    ]


def test_overlap_is_half_open_and_per_door(mconn: sqlite3.Connection) -> None:
    _window(mconn)
    with pytest.raises(ConflictError, match="already has maintenance"):
        _window(mconn, start=f"{DAY}T17:00:00Z", end=f"{DAY}T20:00:00Z")
    evening = _window(mconn, start=f"{DAY}T18:00:00Z", end=f"{DAY}T20:00:00Z")
    other = _window(mconn, door="DOCK-2")
    assert evening["starts_at"] == f"{DAY}T18:00:00Z"
    assert other["door_code"] == "DOCK-2"
    assert len(doormaint.list_windows(mconn, door_code="dock-1")) == 2


def test_booked_appointments_refused_unless_allowed(mconn: sqlite3.Connection) -> None:
    dock.book_appointment(
        mconn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T08:00:00Z",
        window_end=f"{DAY}T10:00:00Z",
    )
    with pytest.raises(ConflictError, match="still holds 1 appointment"):
        _window(mconn)
    assert doormaint.list_windows(mconn) == []
    created = _window(mconn, allow_booked=True)
    assert len(created["appointment_conflicts"]) == 1
    with pytest.raises(ConflictError, match="under maintenance"):
        doormaint.refuse_if_under_maintenance(
            mconn, "DOCK-1", f"{DAY}T12:00:00Z", f"{DAY}T13:00:00Z"
        )
    # Touching the window end books cleanly.
    doormaint.refuse_if_under_maintenance(mconn, "DOCK-1", f"{DAY}T18:00:00Z", f"{DAY}T19:00:00Z")


def test_check_instant_boundaries(mconn: sqlite3.Connection) -> None:
    _window(mconn)
    assert (
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T06:00:00Z")["under_maintenance"]
        is True
    )
    assert (
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T17:59:59Z")["under_maintenance"]
        is True
    )
    assert (
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T18:00:00Z")["under_maintenance"]
        is False
    )
    assert (
        doormaint.check_maintenance(mconn, "DOCK-2", f"{DAY}T09:00:00Z")["under_maintenance"]
        is False
    )
    with pytest.raises(NotFoundError, match="dock door"):
        doormaint.check_maintenance(mconn, "DOCK-9", f"{DAY}T09:00:00Z")


def test_update_complete_and_cancel_lifecycle(mconn: sqlite3.Connection) -> None:
    created = _window(mconn, contractor="Doorworks Ltd", work_order="WO-1042")
    unchanged = doormaint.update_window(mconn, created["id"], work="Leveller overhaul")
    assert unchanged["changed"] == []
    moved = doormaint.update_window(mconn, created["id"], ends_at=f"{DAY}T20:00:00Z", contractor="")
    assert moved["changed"] == ["ends_at", "contractor"]
    assert moved["contractor"] == ""
    completed = doormaint.complete_window(mconn, created["id"], actor="ops")
    assert completed["status"] == "completed"
    assert completed["changed"] == ["status"]
    again = doormaint.complete_window(mconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="completed and cannot become cancelled"):
        doormaint.cancel_window(mconn, created["id"])
    with pytest.raises(StateError, match="completed and cannot change"):
        doormaint.update_window(mconn, created["id"], work="Again")
    # The completed slot can be scheduled again, then cancelled.
    recreated = _window(mconn, end=f"{DAY}T20:00:00Z")
    assert recreated["id"] != created["id"]
    cancelled = doormaint.cancel_window(mconn, recreated["id"], actor="ops")
    assert cancelled["status"] == "cancelled"
    assert (
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T09:00:00Z")["under_maintenance"]
        is False
    )
    audit = mconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'dock_door_maintenance' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "door_maintenance.created",
        "door_maintenance.updated",
        "door_maintenance.completed",
        "door_maintenance.created",
        "door_maintenance.cancelled",
    ]


def test_validation_and_door_state(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="must be after"):
        _window(mconn, start=f"{DAY}T18:00:00Z", end=f"{DAY}T06:00:00Z")
    with pytest.raises(ValidationError, match="cannot exceed"):
        _window(mconn, end="2027-12-01T00:00:00Z")
    with pytest.raises(ValidationError, match="timezone"):
        _window(mconn, start=f"{DAY}T06:00:00")
    for bad_work in ("", "   ", "Bad\nwork", "x" * 201, "Bad\u202ework"):
        with pytest.raises(ValidationError, match="maintenance work"):
            _window(mconn, work=bad_work)
    with pytest.raises(ValidationError, match="contractor"):
        _window(mconn, contractor="x" * 121)
    with pytest.raises(ValidationError, match="work order"):
        _window(mconn, work_order="bad order!")
    with pytest.raises(ValidationError, match="allow_booked must be true or false"):
        _window(mconn, allow_booked=1)
    with pytest.raises(NotFoundError, match="dock door"):
        _window(mconn, door="DOCK-9")
    dock.set_door_status(mconn, "DOCK-2", status="retired")
    with pytest.raises(StateError, match="retired"):
        _window(mconn, door="DOCK-2")
    with pytest.raises(ValidationError, match="maintenance window id"):
        doormaint.get_window(mconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="maintenance window"):
        doormaint.get_window(mconn, 999)


def test_list_filters(mconn: sqlite3.Connection) -> None:
    first = _window(mconn)
    _window(mconn, door="DOCK-2", start=f"{DAY}T20:00:00Z", end=f"{DAY}T22:00:00Z")
    doormaint.complete_window(mconn, first["id"])
    assert [entry["door_code"] for entry in doormaint.list_windows(mconn)] == [
        "DOCK-1",
        "DOCK-2",
    ]
    assert [entry["door_code"] for entry in doormaint.list_windows(mconn, status="scheduled")] == [
        "DOCK-2"
    ]
    overlapping = doormaint.list_windows(mconn, since=f"{DAY}T19:00:00Z", until=f"{DAY}T21:00:00Z")
    assert [entry["door_code"] for entry in overlapping] == ["DOCK-2"]
    with pytest.raises(ValidationError, match="must be after since"):
        doormaint.list_windows(mconn, since=f"{DAY}T21:00:00Z", until=f"{DAY}T19:00:00Z")


def test_corrupt_rows_fail_closed(mconn: sqlite3.Connection) -> None:
    created = _window(mconn)
    mconn.execute(
        "UPDATE dock_door_maintenance_windows SET work = 'Leveller  overhaul' WHERE id = ?",
        (created["id"],),
    )
    mconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.get_window(mconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T09:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.refuse_if_under_maintenance(
            mconn, "DOCK-1", f"{DAY}T09:00:00Z", f"{DAY}T10:00:00Z"
        )
