"""Adversarial review of the chamber access-hold register (round 38)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chamberhold, chambers
from frostline.chamberhold_schema import apply_chamberhold_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_chamberhold_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Chamber FZ-01",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    yield conn


def _hold(
    conn: sqlite3.Connection,
    reason: str = "Refrigerant leak at evaporator",
    **kwargs: object,
) -> dict:
    return chamberhold.place_hold(
        conn,
        "FZ-01",
        reason,
        actor="safety",
        **kwargs,  # type: ignore[arg-type]
    )


def test_noncanonical_stored_chamber_code_still_fences(
    hconn: sqlite3.Connection,
) -> None:
    hold = _hold(hconn, severity="critical")
    # Chamber codes are stored canonical, so only a hand-restored
    # row can carry a padded, blob, or lookalike-padded code. The
    # per-chamber lookup matched through COLLATE NOCASE alone, so
    # those spellings never matched the chamber they fence:
    # check reported the chamber clear and the movement guard
    # waved stock through, while list called the row incoherent.
    for stored in (" FZ-01 ", "\tFZ-01", sqlite3.Binary(b"FZ-01"), "FZ\u200b-01"):
        hconn.execute(
            "UPDATE chamber_access_holds SET chamber_code = ? WHERE id = ?",
            (stored, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.check_chamber_hold(hconn, "FZ-01")
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.refuse_if_access_held(hconn, "FZ-01")
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.list_holds(hconn)
        # Placing must not quietly stack a second active hold
        # beside the hidden one either.
        with pytest.raises(DatabaseError, match="incoherent"):
            _hold(hconn, reason="Calibration overdue")
        hconn.execute(
            "UPDATE chamber_access_holds SET chamber_code = 'FZ-01' WHERE id = ?",
            (hold["id"],),
        )
        hconn.commit()
    # Restored to canonical, the fence stands and release repairs.
    with pytest.raises(StateError, match="critical safety access hold"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    released = chamberhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    chamberhold.refuse_if_access_held(hconn, "FZ-01")


def test_two_active_holds_release_is_the_repair_path(hconn: sqlite3.Connection) -> None:
    first = _hold(hconn)
    # Only a hand-restored row can make two active holds: drop the
    # partial unique index and insert the twin directly.
    hconn.execute("DROP INDEX idx_chamber_access_holds_active_identity")
    hconn.execute(
        "INSERT INTO chamber_access_holds (chamber_code, category, severity, reason, "
        "status, created_at, created_by, updated_at, updated_by) "
        "VALUES ('FZ-01', 'calibration', 'minor', 'Calibration overdue', 'active', "
        "'2026-12-27T00:00:00Z', 'safety', '2026-12-27T00:00:00Z', 'safety')"
    )
    hconn.commit()
    with pytest.raises(DatabaseError, match="already has active hold"):
        chamberhold.get_hold(hconn, first["id"])
    with pytest.raises(DatabaseError, match="already has active hold"):
        chamberhold.check_chamber_hold(hconn, "FZ-01")
    with pytest.raises(DatabaseError, match="already has active hold"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    # Releasing judges only the hold being released, so the set can
    # be repaired instead of the chamber being stuck forever.
    released = chamberhold.release_hold(hconn, first["id"], actor="safety")
    assert released["status"] == "released"
    checked = chamberhold.check_chamber_hold(hconn, "FZ-01")
    assert checked["on_hold"] is True
    assert checked["hold"]["reason"] == "Calibration overdue"


def test_orphan_hold_blocks_movement_and_releases(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    hconn.execute("DELETE FROM chambers WHERE code = 'FZ-01'")
    hconn.commit()
    # Reads refuse the unknown chamber, but the movement guard
    # still blocks on the orphan hold and release stays open.
    with pytest.raises(NotFoundError):
        chamberhold.get_hold(hconn, hold["id"])
    with pytest.raises(StateError, match="access hold"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    released = chamberhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    chamberhold.refuse_if_access_held(hconn, "FZ-01")


def test_stored_corruption_fails_closed_every_door(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn, review_by="2027-01-15")
    # A basic-format review date, a blob reason, release wording
    # on an active hold, and a padded creator are all shapes the
    # service never stores; every door must judge them
    # incoherent, none may crash raw or wave movement through.
    for column, value in (
        ("review_by", "20270115"),
        ("reason", sqlite3.Binary(b"Leak")),
        ("release_note", "Already released"),
        ("created_by", " safety "),
    ):
        hconn.execute(
            f"UPDATE chamber_access_holds SET {column} = ? WHERE id = ?",
            (value, hold["id"]),
        )
        hconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.get_hold(hconn, hold["id"])
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.list_holds(hconn)
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.check_chamber_hold(hconn, "FZ-01")
        with pytest.raises(DatabaseError, match="incoherent"):
            chamberhold.refuse_if_access_held(hconn, "FZ-01")
        hconn.execute(
            "UPDATE chamber_access_holds SET review_by = '2027-01-15', "
            "reason = 'Refrigerant leak at evaporator', release_note = '', "
            "created_by = 'safety' WHERE id = ?",
            (hold["id"],),
        )
        hconn.commit()
    assert chamberhold.check_chamber_hold(hconn, "FZ-01")["on_hold"] is True


def test_caller_fields_and_hostile_wording_guards(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    # Invisible padding and lookalikes are refused; genuine
    # non-ASCII wording records.
    with pytest.raises(ValidationError):
        chamberhold.update_hold(hconn, hold["id"], reason="Refrigerant\u200bleak", actor="safety")
    with pytest.raises(ValidationError):
        chamberhold.update_hold(hconn, hold["id"], reason="\u212aelvin sign", actor="safety")
    shown = chamberhold.update_hold(hconn, hold["id"], reason="تسرب غاز التبريد", actor="safety")
    assert shown["reason"] == "تسرب غاز التبريد"
    # The caller's fields are judged before stored state, so a bad
    # severity or a non-text review date surfaces as validation
    # even on a missing hold, and a hostile release note even
    # before the hold is looked up.
    with pytest.raises(ValidationError, match="chamber hold severity"):
        chamberhold.update_hold(hconn, 999, severity="huge", actor="safety")
    with pytest.raises(ValidationError, match="review by"):
        chamberhold.update_hold(hconn, 999, review_by=20270115, actor="safety")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="release note"):
        chamberhold.release_hold(hconn, 999, note="Bad\u202enote", actor="safety")
    # A hostile actor is refused even on a no-op update and on
    # re-release, before anything is written.
    with pytest.raises(ValidationError):
        chamberhold.update_hold(hconn, hold["id"], actor="saf\u200bety")
    chamberhold.release_hold(hconn, hold["id"], actor="safety")
    with pytest.raises(ValidationError):
        chamberhold.release_hold(hconn, hold["id"], actor="saf\u200bety")
    # A lookalike chamber code cannot slip past the movement
    # guard on a pre-migration database with no hold table.
    hconn.execute("DROP TABLE chamber_access_holds")
    hconn.commit()
    with pytest.raises(ValidationError, match="chamber code"):
        chamberhold.refuse_if_access_held(hconn, "FZ-\u212a1")
    chamberhold.refuse_if_access_held(hconn, "FZ-01")


def test_decommissioned_chamber_keeps_hold_history(hconn: sqlite3.Connection) -> None:
    hold = _hold(hconn)
    chambers.update_chamber(hconn, "FZ-01", status="decommissioned")
    # History stays readable, rewordable, and releasable, and the
    # fence still blocks movement; only a new hold is refused.
    assert chamberhold.check_chamber_hold(hconn, "FZ-01")["on_hold"] is True
    with pytest.raises(StateError, match="access hold"):
        chamberhold.refuse_if_access_held(hconn, "FZ-01")
    shown = chamberhold.update_hold(
        hconn, hold["id"], reason="Leak confirmed, chamber retired", actor="safety"
    )
    assert shown["changed"] == ["reason"]
    released = chamberhold.release_hold(hconn, hold["id"], actor="safety")
    assert released["status"] == "released"
    with pytest.raises(StateError, match="decommissioned"):
        _hold(hconn, reason="Calibration overdue")
