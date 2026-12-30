"""Adversarial review of the dock door access-hold register (round 39)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, doorhold
from frostline.doorhold_schema import apply_doorhold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_doorhold_schema(conn)
    dock.create_door(conn, code="DOCK-1", kind="inbound")
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Leveller plate cracked",
    **kwargs: object,
) -> dict:
    return doorhold.place_hold(
        conn,
        "DOCK-1",
        reason,
        actor="safety",
        **kwargs,  # type: ignore[arg-type]
    )


def test_nontext_stored_fields_fail_closed_as_incoherent(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn, review_by="2027-01-15")
    # The domain cleaners run while the checks tuple is built,
    # before present_hold can convert their refusal, so a blob
    # or integer stored value escaped as a caller-style
    # ValidationError instead of the incoherent-row DatabaseError
    # every other corrupt shape raises. Stored corruption must
    # fail closed the same way at every door. The category and
    # severity CHECKs would refuse two shapes at write time, so
    # the hand-restore is staged with checks ignored, the way a
    # restored file could carry them.
    hconn.execute("PRAGMA ignore_check_constraints = ON")
    for column, value in (
        ("door_code", sqlite3.Binary(b"DOCK-1")),
        ("category", sqlite3.Binary(b"safety")),
        ("severity", 3),
        ("reason", sqlite3.Binary(b"Cracked")),
        ("note", sqlite3.Binary(b"Hinge B")),
        ("review_by", 20270115),
        ("release_note", sqlite3.Binary(b"Replaced")),
    ):
        hconn.execute(
            f"UPDATE dock_door_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.list_holds(hconn)
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.check_door_hold(hconn, "DOCK-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.refuse_if_door_held(hconn, "DOCK-1")
        hconn.execute(
            "UPDATE dock_door_holds SET door_code = 'DOCK-1', category = 'safety', "
            "severity = 'major', reason = 'Leveller plate cracked', note = '', "
            "review_by = '2027-01-15', release_note = '' WHERE id = ?",
            (hold["id"],),
        )
        hconn.commit()
    assert doorhold.check_door_hold(hconn, "DOCK-1")["on_hold"] is True


def test_noncanonical_stored_door_code_still_fences(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn, severity="critical", category="damage")
    # A padded or lookalike-padded stored code never matches the
    # door it fences through COLLATE NOCASE; judging every row
    # first keeps check, placing, and the booking guard closed.
    for stored in (" DOCK-1 ", "\tDOCK-1", "DOCK\u200b-1", "dock-1"):
        hconn.execute(
            "UPDATE dock_door_holds SET door_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.check_door_hold(hconn, "DOCK-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            doorhold.refuse_if_door_held(hconn, "DOCK-1")
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, reason="Seal torn")
        hconn.execute(
            "UPDATE dock_door_holds SET door_code = 'DOCK-1' WHERE id = ?",
            (hold["id"],),
        )
        hconn.commit()
    with pytest.raises(StateError, match="critical damage access hold"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    released = doorhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    doorhold.refuse_if_door_held(hconn, "DOCK-1")


def test_two_active_holds_release_is_the_repair_path(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    hconn.execute("DROP INDEX idx_dock_door_holds_active_identity")
    hconn.execute(
        "INSERT INTO dock_door_holds (door_code, category, severity, reason, "
        "status, created_at, created_by, updated_at, updated_by) "
        "VALUES ('DOCK-1', 'security', 'minor', 'Gate sensor fault', 'active', "
        "'2026-12-27T00:00:00Z', 'safety', '2026-12-27T00:00:00Z', 'safety')"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        doorhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        doorhold.check_door_hold(hconn, "DOCK-1")
    with pytest.raises(DatabaseError, match="already has active hold"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    released = doorhold.release_hold(hconn, first["id"], actor="safety")
    assert released["status"] == "released"
    checked = doorhold.check_door_hold(hconn, "DOCK-1")
    assert checked["on_hold"] is True
    assert checked["hold"]["reason"] == "Gate sensor fault"


def test_orphan_hold_blocks_booking_and_releases(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    hconn.execute("DELETE FROM dock_doors WHERE code = 'DOCK-1'")
    hconn.commit()
    with pytest.raises(NotFoundError):
        doorhold.get_hold(hconn, hold["id"])
    with pytest.raises(StateError, match="access hold"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    released = doorhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    doorhold.refuse_if_door_held(hconn, "DOCK-1")


def test_caller_fields_and_hostile_wording_guards(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    with pytest.raises(ValidationError):
        doorhold.update_hold(hconn, hold["id"], reason="Leveller\u200bplate", actor="safety")
    with pytest.raises(ValidationError):
        doorhold.update_hold(hconn, hold["id"], reason="\u212aelvin sign", actor="safety")
    shown = doorhold.update_hold(hconn, hold["id"], reason="لوحة التسوية مكسورة", actor="safety")
    assert shown["reason"] == "لوحة التسوية مكسورة"
    # Caller fields are judged before stored state.
    with pytest.raises(ValidationError, match="door hold severity"):
        doorhold.update_hold(hconn, 999, severity="huge", actor="safety")
    with pytest.raises(ValidationError, match="review by"):
        doorhold.update_hold(hconn, 999, review_by=20270115, actor="safety")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        doorhold.release_hold(hconn, 999, note="Bad\u202enote", actor="safety")
    # A hostile actor is refused even on a no-op and re-release.
    with pytest.raises(ValidationError):
        doorhold.update_hold(hconn, hold["id"], actor="saf\u200bety")
    doorhold.release_hold(hconn, hold["id"], actor="safety")
    with pytest.raises(ValidationError):
        doorhold.release_hold(hconn, hold["id"], actor="saf\u200bety")
    # A lookalike door code cannot slip past the booking guard
    # on a pre-migration database with no hold table.
    hconn.execute("DROP TABLE dock_door_holds")
    hconn.commit()
    with pytest.raises(ValidationError, match="door code"):
        doorhold.refuse_if_door_held(hconn, "DOCK-\u212a1")
    doorhold.refuse_if_door_held(hconn, "DOCK-1")


def test_retired_door_keeps_hold_history(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    dock.set_door_status(hconn, "DOCK-1", status="retired")
    assert doorhold.check_door_hold(hconn, "DOCK-1")["on_hold"] is True
    with pytest.raises(StateError, match="access hold"):
        doorhold.refuse_if_door_held(hconn, "DOCK-1")
    shown = doorhold.update_hold(
        hconn, hold["id"], reason="Leveller cracked, door retired", actor="safety"
    )
    assert shown["changed"] == ["reason"]
    released = doorhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    with pytest.raises(StateError, match="retired"):
        _hold(hconn, reason="Seal torn")
