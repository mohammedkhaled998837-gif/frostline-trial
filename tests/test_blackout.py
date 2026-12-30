"""Service tests for dock door blackout windows."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import blackout, dock, sites
from frostline.blackout_schema import apply_blackout_schema
from frostline.dock_schema import apply_dock_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

DAY = "2026-12-28"


@pytest.fixture()
def bconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    apply_blackout_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    yield conn


def _blackout(
    conn: sqlite3.Connection,
    *,
    door: str = "DOCK-1",
    start: str = f"{DAY}T06:00:00Z",
    end: str = f"{DAY}T18:00:00Z",
    reason: str = "Seal  replacement",
    **kwargs: object,
) -> dict:
    return blackout.create_blackout(
        conn,
        door,
        start,
        end,
        reason,
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS dock_door_blackouts")
    conn.commit()
    with pytest.raises(DatabaseError, match="blackout table is missing"):
        blackout.create_blackout(conn, "DOCK-1", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z", "Seal")
    apply_blackout_schema(conn)
    apply_blackout_schema(conn)  # second apply is a no-op
    apply_dock_schema(conn)
    dock.create_door(conn, code="DOCK-9", kind="both")
    created = blackout.create_blackout(
        conn, "dock-9", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z", "Seal"
    )
    assert created["door_code"] == "DOCK-9"


def test_create_canonicalises_and_audits(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn, start=f"{DAY}T08:00:00+02:00")
    assert created["door_code"] == "DOCK-1"
    assert created["starts_at"] == f"{DAY}T06:00:00Z"
    assert created["reason"] == "Seal replacement"
    assert created["status"] == "active"
    assert created["appointment_conflicts"] == []
    audit = bconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'dock_door_blackout'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("blackout.created", f"DOCK-1/{created['id']}")
    ]


def test_overlap_is_half_open_and_per_door(bconn: sqlite3.Connection) -> None:
    _blackout(bconn)
    with pytest.raises(ConflictError, match="already blacked out"):
        _blackout(bconn, start=f"{DAY}T17:00:00Z", end=f"{DAY}T20:00:00Z")
    # Touching windows and another door share cleanly.
    evening = _blackout(bconn, start=f"{DAY}T18:00:00Z", end=f"{DAY}T20:00:00Z")
    other = _blackout(bconn, door="DOCK-2")
    assert evening["starts_at"] == f"{DAY}T18:00:00Z"
    assert other["door_code"] == "DOCK-2"
    assert len(blackout.list_blackouts(bconn, door_code="dock-1")) == 2


def test_booked_appointments_refused_unless_allowed(bconn: sqlite3.Connection) -> None:
    dock.book_appointment(
        bconn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T08:00:00Z",
        window_end=f"{DAY}T10:00:00Z",
    )
    with pytest.raises(ConflictError, match="still holds 1 appointment"):
        _blackout(bconn)
    assert blackout.list_blackouts(bconn) == []
    created = _blackout(bconn, allow_booked=True)
    assert [entry["number"] for entry in created["appointment_conflicts"]] == [
        created["appointment_conflicts"][0]["number"]
    ]
    window = blackout.check_window(bconn, "DOCK-1", f"{DAY}T12:00:00Z", f"{DAY}T13:00:00Z")
    assert window["available"] is False
    assert len(window["blackouts"]) == 1
    assert window["appointments"] == []


def test_check_instant_boundaries(bconn: sqlite3.Connection) -> None:
    _blackout(bconn)
    assert blackout.check_blackout(bconn, "DOCK-1", f"{DAY}T06:00:00Z")["blacked_out"] is True
    assert blackout.check_blackout(bconn, "DOCK-1", f"{DAY}T17:59:59Z")["blacked_out"] is True
    assert blackout.check_blackout(bconn, "DOCK-1", f"{DAY}T18:00:00Z")["blacked_out"] is False
    assert blackout.check_blackout(bconn, "DOCK-2", f"{DAY}T09:00:00Z")["blacked_out"] is False
    with pytest.raises(NotFoundError, match="dock door"):
        blackout.check_blackout(bconn, "DOCK-9", f"{DAY}T09:00:00Z")


def test_update_and_cancel_lifecycle(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn)
    unchanged = blackout.update_blackout(bconn, created["id"], reason="Seal replacement")
    assert unchanged["changed"] == []
    moved = blackout.update_blackout(bconn, created["id"], ends_at=f"{DAY}T20:00:00Z")
    assert moved["changed"] == ["ends_at"]
    with pytest.raises(ConflictError, match="already blacked out"):
        other = _blackout(bconn, start=f"{DAY}T21:00:00Z", end=f"{DAY}T22:00:00Z")
        blackout.update_blackout(bconn, other["id"], starts_at=f"{DAY}T19:00:00Z")
    cancelled = blackout.cancel_blackout(bconn, created["id"], actor="ops")
    assert cancelled["status"] == "cancelled"
    assert cancelled["changed"] == ["status"]
    again = blackout.cancel_blackout(bconn, created["id"], actor="ops")
    assert again["changed"] == []
    with pytest.raises(StateError, match="cancelled and cannot change"):
        blackout.update_blackout(bconn, created["id"], reason="Again")
    # The cancelled slot can be recorded again.
    recreated = _blackout(bconn, end=f"{DAY}T20:00:00Z")
    assert recreated["id"] != created["id"]
    audit = bconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'dock_door_blackout' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "blackout.created",
        "blackout.updated",
        "blackout.created",
        "blackout.cancelled",
        "blackout.created",
    ]


def test_validation_and_door_state(bconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="must be after"):
        _blackout(bconn, start=f"{DAY}T18:00:00Z", end=f"{DAY}T06:00:00Z")
    with pytest.raises(ValidationError, match="cannot exceed"):
        _blackout(bconn, end="2028-01-01T00:00:00Z")
    with pytest.raises(ValidationError, match="timezone"):
        _blackout(bconn, start=f"{DAY}T06:00:00")
    with pytest.raises(ValidationError, match="whole second"):
        _blackout(bconn, start=f"{DAY}T06:00:00.500Z")
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="blackout reason"):
            _blackout(bconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="allow_booked must be true or false"):
        _blackout(bconn, allow_booked=1)
    with pytest.raises(NotFoundError, match="dock door"):
        _blackout(bconn, door="DOCK-9")
    dock.set_door_status(bconn, "DOCK-2", status="retired")
    with pytest.raises(StateError, match="retired"):
        _blackout(bconn, door="DOCK-2")
    with pytest.raises(ValidationError, match="blackout id"):
        blackout.get_blackout(bconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="dock door blackout"):
        blackout.get_blackout(bconn, 999)


def test_list_filters(bconn: sqlite3.Connection) -> None:
    first = _blackout(bconn)
    _blackout(bconn, door="DOCK-2", start=f"{DAY}T20:00:00Z", end=f"{DAY}T22:00:00Z")
    blackout.cancel_blackout(bconn, first["id"])
    assert [entry["door_code"] for entry in blackout.list_blackouts(bconn)] == [
        "DOCK-1",
        "DOCK-2",
    ]
    assert [entry["door_code"] for entry in blackout.list_blackouts(bconn, status="active")] == [
        "DOCK-2"
    ]
    overlapping = blackout.list_blackouts(bconn, since=f"{DAY}T19:00:00Z", until=f"{DAY}T21:00:00Z")
    assert [entry["door_code"] for entry in overlapping] == ["DOCK-2"]
    with pytest.raises(ValidationError, match="must be after since"):
        blackout.list_blackouts(bconn, since=f"{DAY}T21:00:00Z", until=f"{DAY}T19:00:00Z")


def test_corrupt_rows_fail_closed(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn)
    bconn.execute(
        "UPDATE dock_door_blackouts SET reason = 'Seal  replacement' WHERE id = ?",
        (created["id"],),
    )
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.get_blackout(bconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.check_blackout(bconn, "DOCK-1", f"{DAY}T09:00:00Z")
