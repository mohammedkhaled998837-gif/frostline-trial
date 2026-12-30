"""Service tests for the dock door access-hold register."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, doorhold
from frostline.doorhold_schema import apply_doorhold_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_doorhold_schema(conn)
    dock.create_door(conn, code="DOCK-1", kind="inbound")
    dock.create_door(conn, code="DOCK-2", kind="outbound")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    *,
    door: str = "DOCK-1",
    reason: str = "Leveller  plate cracked",
    **kwargs: object,
) -> dict:
    return doorhold.place_hold(
        conn,
        door,
        reason,
        actor="safety",
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS dock_door_holds")
    conn.commit()
    with pytest.raises(DatabaseError, match="dock door access hold table is missing"):
        doorhold.place_hold(conn, "DOCK-1", "Leveller plate cracked")
    # The booking-side refusal tolerates the missing table, but
    # still judges the code it was handed.
    doorhold.refuse_if_door_held(conn, "DOCK-1")
    with pytest.raises(ValidationError, match="door code"):
        doorhold.refuse_if_door_held(conn, "DOCK-\u212a1")
    apply_doorhold_schema(conn)
    apply_doorhold_schema(conn)  # second apply is a no-op
    dock.create_door(conn, code="DOCK-1")
    created = doorhold.place_hold(conn, "dock-1", "Leveller plate cracked")
    assert created["door_code"] == "DOCK-1"


def test_place_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _hold(
        hconn,
        category="damage",
        severity="critical",
        note="Plate  hinge B",
        review_by="2027-01-15",
    )
    assert created["door_code"] == "DOCK-1"
    assert created["category"] == "damage"
    assert created["severity"] == "critical"
    assert created["reason"] == "Leveller plate cracked"
    assert created["note"] == "Plate hinge B"
    assert created["review_by"] == "2027-01-15"
    assert created["status"] == "active"
    assert created["released_at"] == ""
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'dock_door_hold'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("door_hold.placed", f"DOCK-1/{created['id']}")
    ]


def test_one_active_hold_per_door(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    with pytest.raises(ConflictError, match="already has active access hold"):
        _hold(hconn, reason="Seal torn")
    other = _hold(hconn, door="DOCK-2")
    assert other["door_code"] == "DOCK-2"
    doorhold.release_hold(hconn, first["id"], actor="safety")
    replacement = _hold(hconn, reason="Seal torn")
    assert replacement["id"] != first["id"]
    assert [hold["id"] for hold in doorhold.list_holds(hconn, door_code="dock-1")] == [
        replacement["id"],
        first["id"],
    ]


def test_check_and_refusal(hconn: sqlite3.Connection) -> None:
    assert doorhold.check_door_hold(hconn, "DOCK-1") == {
        "door_code": "DOCK-1",
        "on_hold": False,
        "hold": None,
    }
    doorhold.refuse_if_door_held(hconn, "DOCK-1")
    created = _hold(hconn, category="contamination", severity="critical")
    checked = doorhold.check_door_hold(hconn, "dock-1")
    assert checked["on_hold"] is True
    assert checked["hold"]["id"] == created["id"]
    with pytest.raises(StateError, match="critical contamination access hold"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    doorhold.release_hold(hconn, created["id"])
    assert doorhold.check_door_hold(hconn, "DOCK-1")["on_hold"] is False
    doorhold.refuse_if_door_held(hconn, "DOCK-1")
    with pytest.raises(NotFoundError, match="dock door"):
        doorhold.check_door_hold(hconn, "DOCK-99")


def test_update_and_release_lifecycle(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn, note="Hinge B", review_by="2027-01-15")
    unchanged = doorhold.update_hold(hconn, created["id"], reason="Leveller plate cracked")
    assert unchanged["changed"] == []
    moved = doorhold.update_hold(
        hconn,
        created["id"],
        note="",
        category="maintenance",
        severity="minor",
        review_by="2027-01-20",
    )
    assert moved["changed"] == ["category", "severity", "note", "review_by"]
    assert moved["note"] == ""
    released = doorhold.release_hold(
        hconn, created["id"], note="Leveller  replaced and load-tested", actor="safety"
    )
    assert released["status"] == "released"
    assert released["changed"] == ["status"]
    assert released["release_note"] == "Leveller replaced and load-tested"
    assert released["released_by"] == "safety"
    again = doorhold.release_hold(hconn, created["id"], actor="safety")
    assert again["changed"] == []
    with pytest.raises(StateError, match="released and cannot change"):
        doorhold.update_hold(hconn, created["id"], reason="Again")
    audit = hconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'dock_door_hold' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in audit] == [
        "door_hold.placed",
        "door_hold.updated",
        "door_hold.released",
    ]


def test_validation_and_door_state(hconn: sqlite3.Connection) -> None:
    for bad_reason in ("", "   ", "Bad\nreason", "x" * 201, "Bad\u202ereason"):
        with pytest.raises(ValidationError, match="door hold reason"):
            _hold(hconn, reason=bad_reason)
    with pytest.raises(ValidationError, match="door hold note"):
        _hold(hconn, note="x" * 201)
    with pytest.raises(ValidationError, match="door hold category"):
        _hold(hconn, category="spooky")
    with pytest.raises(ValidationError, match="door hold severity"):
        _hold(hconn, severity="huge")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by="15/01/2027")
    with pytest.raises(ValidationError, match="review by"):
        _hold(hconn, review_by=20270115)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="dock door"):
        _hold(hconn, door="DOCK-99")
    # A door already in maintenance may still be fenced off.
    dock.set_door_status(hconn, "DOCK-2", status="maintenance")
    assert _hold(hconn, door="DOCK-2")["status"] == "active"
    dock.set_door_status(hconn, "DOCK-1", status="retired")
    with pytest.raises(StateError, match="retired"):
        _hold(hconn)
    with pytest.raises(ValidationError, match="door hold id"):
        doorhold.get_hold(hconn, True)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="dock door access hold"):
        doorhold.get_hold(hconn, 999)


def test_list_filters(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn, category="contamination", severity="critical")
    _hold(hconn, door="DOCK-2", category="damage", severity="minor")
    doorhold.release_hold(hconn, first["id"])
    assert [hold["door_code"] for hold in doorhold.list_holds(hconn)] == ["DOCK-2", "DOCK-1"]
    assert [hold["door_code"] for hold in doorhold.list_holds(hconn, status="active")] == ["DOCK-2"]
    assert [hold["door_code"] for hold in doorhold.list_holds(hconn, category="contamination")] == [
        "DOCK-1"
    ]
    assert [hold["door_code"] for hold in doorhold.list_holds(hconn, severity="minor")] == [
        "DOCK-2"
    ]
    assert [hold["door_code"] for hold in doorhold.list_holds(hconn, door_code="dock-1")] == [
        "DOCK-1"
    ]
    with pytest.raises(ValidationError, match="door hold status"):
        doorhold.list_holds(hconn, status="pending")


def test_corrupt_rows_fail_closed(hconn: sqlite3.Connection) -> None:
    created = _hold(hconn)
    hconn.execute(
        "UPDATE dock_door_holds SET reason = 'Leveller  plate cracked' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        doorhold.get_hold(hconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        doorhold.check_door_hold(hconn, "DOCK-1")
    with pytest.raises(DatabaseError, match="incoherent"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    # Releasing judges only the hold itself, so a canonical orphan
    # can still be released as the repair path.
    hconn.execute(
        "UPDATE dock_door_holds SET reason = 'Leveller plate cracked', "
        "door_code = 'DOCK-99' WHERE id = ?",
        (created["id"],),
    )
    hconn.commit()
    with pytest.raises(NotFoundError, match="dock door"):
        doorhold.get_hold(hconn, created["id"])
    released = doorhold.release_hold(hconn, created["id"], actor="safety")
    assert released["status"] == "released"
