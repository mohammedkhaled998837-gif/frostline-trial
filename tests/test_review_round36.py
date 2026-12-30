"""Adversarial review of the location quarantine register (round 36)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import locations, quarantine
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.quarantine_schema import apply_quarantine_schema
from helpers import seed_chamber


@pytest.fixture()
def qconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_quarantine_schema(conn)
    seed_chamber(conn)
    locations.create_location(conn, chamber_code="FZ-01", code="A-01-2")
    yield conn


def _hold(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return quarantine.place_hold(
        conn,
        "A-01-2",
        "Pest droppings found",
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def test_non_text_review_by_is_typed_not_raw(qconn: sqlite3.Connection) -> None:
    # A blob or integer review date crashed raw (TypeError from
    # date.fromisoformat, AttributeError from int.strip) instead of
    # the typed validation every other field gets.
    for bad in (b"2027-01-15", 20270115):
        with pytest.raises(ValidationError, match="review by"):
            _hold(qconn, review_by=bad)
    hold = _hold(qconn)
    with pytest.raises(ValidationError, match="review by"):
        quarantine.update_hold(qconn, hold["id"], review_by=b"2027-01-15", actor="ops")  # type: ignore[arg-type]
    # The caller's bad date is judged before stored state, so it
    # surfaces even on a missing hold.
    with pytest.raises(ValidationError, match="review by"):
        quarantine.update_hold(qconn, 999, review_by=20270115, actor="ops")  # type: ignore[arg-type]


def test_stored_non_text_review_by_fails_closed(qconn: sqlite3.Connection) -> None:
    hold = _hold(qconn)
    qconn.execute(
        "UPDATE location_quarantine_holds SET review_by = ? WHERE id = ?",
        (sqlite3.Binary(b"2027-01-15"), hold["id"]),
    )
    qconn.commit()
    # Every door judges the stored row fail-closed as incoherent;
    # none may crash raw, and movement refusal must block, not wave
    # the location through on an exception type scripts do not catch.
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.get_hold(qconn, hold["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.list_holds(qconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.check_quarantine(qconn, "A-01-2")
    with pytest.raises(DatabaseError, match="incoherent"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")


def test_two_active_holds_release_is_the_repair_path(qconn: sqlite3.Connection) -> None:
    first = _hold(qconn)
    # Only a hand-restored row can make two active holds: drop the
    # partial unique index and insert the twin directly.
    qconn.execute("DROP INDEX idx_location_quarantine_holds_active_identity")
    qconn.execute(
        "INSERT INTO location_quarantine_holds (location_code, zone_kind, reason, "
        "status, created_at, created_by, updated_at, updated_by) "
        "VALUES ('A-01-2', 'pest', 'Second sighting', 'active', "
        "'2026-12-27T00:00:00Z', 'ops', '2026-12-27T00:00:00Z', 'ops')"
    )
    qconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        quarantine.check_quarantine(qconn, "A-01-2")
    # Releasing judges only the hold being released, so the set can
    # be repaired instead of the location being stuck forever.
    released = quarantine.release_hold(qconn, first["id"], actor="ops")
    assert released["status"] == "released"
    checked = quarantine.check_quarantine(qconn, "A-01-2")
    assert checked["quarantined"] is True
    assert checked["hold"]["reason"] == "Second sighting"


def test_orphan_hold_blocks_movement_and_releases(qconn: sqlite3.Connection) -> None:
    hold = _hold(qconn)
    qconn.execute("DELETE FROM locations WHERE code = 'A-01-2'")
    qconn.commit()
    # Reads refuse the unknown location, but the movement guard
    # still blocks on the orphan hold and release stays open.
    with pytest.raises(NotFoundError):
        quarantine.get_hold(qconn, hold["id"])
    with pytest.raises(StateError, match="under quality quarantine"):
        quarantine.refuse_if_quarantined(qconn, "A-01-2")
    released = quarantine.release_hold(qconn, hold["id"], actor="ops")
    assert released["status"] == "released"
    quarantine.refuse_if_quarantined(qconn, "A-01-2")


def test_hostile_wording_and_actor_guards(qconn: sqlite3.Connection) -> None:
    hold = _hold(qconn)
    # Invisible padding and lookalikes are refused; genuine
    # non-ASCII wording records.
    with pytest.raises(ValidationError):
        quarantine.update_hold(qconn, hold["id"], reason="Pest\u200bdroppings", actor="ops")
    with pytest.raises(ValidationError):
        quarantine.update_hold(qconn, hold["id"], reason="\u212aelvin sign", actor="ops")
    shown = quarantine.update_hold(qconn, hold["id"], reason="حشرات في الركن", actor="ops")
    assert shown["reason"] == "حشرات في الركن"
    # A hostile actor is refused even on a no-op update and on
    # re-release, before anything is written.
    with pytest.raises(ValidationError):
        quarantine.update_hold(qconn, hold["id"], actor="op\u200bs")
    quarantine.release_hold(qconn, hold["id"], actor="ops")
    with pytest.raises(ValidationError):
        quarantine.release_hold(qconn, hold["id"], actor="op\u200bs")
