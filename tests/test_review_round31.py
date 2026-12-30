"""Adversarial review round 31: chamber defrost schedules."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chambers, defrost
from frostline.defrost_schema import apply_defrost_schema
from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError

MONDAY = "2026-12-28"


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_defrost_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    yield conn


def _schedule(conn: sqlite3.Connection, **kwargs: object) -> dict:
    values: dict[str, object] = {
        "chamber_code": "FZ-01",
        "weekday": "monday",
        "starts_at": "02:30",
        "duration_minutes": 45,
        "actor": "ops",
    }
    values.update(kwargs)
    return defrost.create_schedule(conn, **values)  # type: ignore[arg-type]


def _insert_raw(
    conn: sqlite3.Connection,
    *,
    chamber_code: str = "FZ-01",
    weekday: int = 0,
    starts_at: str = "02:30",
    note: str = "",
    stamp: str = "2026-12-26T00:00:00Z",
) -> int:
    cursor = conn.execute(
        "INSERT INTO chamber_defrost_schedules (chamber_code, weekday, starts_at, "
        "duration_minutes, note, enabled, created_at, created_by, updated_at, updated_by) "
        "VALUES (?, ?, ?, 45, ?, 1, ?, 'ops', ?, 'ops')",
        (chamber_code, weekday, starts_at, note, stamp, stamp),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def test_calendar_edges_are_typed_not_raw_overflow(dconn: sqlite3.Connection) -> None:
    _schedule(dconn)
    # The next weekly occurrence past the last representable day.
    with pytest.raises(ValidationError, match="calendar"):
        defrost.next_run(dconn, "FZ-01", "9999-12-31T23:59:00Z")
    with pytest.raises(ValidationError, match="calendar"):
        defrost.upcoming(dconn, after="9999-12-31T23:59:00Z")
    with pytest.raises(ValidationError, match="calendar"):
        defrost.check_defrost(dconn, "FZ-01", "9999-12-31T23:59:00Z")
    # A Sunday run spilling into the first Monday would have started
    # before year 1; that instant cannot be represented either.
    _schedule(dconn, weekday="sunday", starts_at="23:40", duration_minutes=45)
    with pytest.raises(ValidationError, match="calendar"):
        defrost.check_defrost(dconn, "FZ-01", "0001-01-01T00:10:00Z")


def test_orphan_schedule_not_presented_when_register_exists(
    dconn: sqlite3.Connection,
) -> None:
    orphan_id = _insert_raw(dconn, chamber_code="FZ-99")
    with pytest.raises(NotFoundError, match="chamber"):
        defrost.get_schedule(dconn, orphan_id)
    with pytest.raises(NotFoundError, match="chamber"):
        defrost.list_schedules(dconn)
    with pytest.raises(NotFoundError, match="chamber"):
        defrost.upcoming(dconn, after=f"{MONDAY}T00:00:00Z")
    # Deleting the orphan stays possible: it is the repair path.
    assert defrost.delete_schedule(dconn, orphan_id)["deleted"] is True


def test_decommissioned_chamber_refuses_disabled_timing_change(
    dconn: sqlite3.Connection,
) -> None:
    parked = _schedule(dconn, enabled=False)
    chambers.update_chamber(dconn, "FZ-01", status="decommissioned")
    with pytest.raises(StateError, match="decommissioned"):
        defrost.update_schedule(dconn, parked["id"], starts_at="04:00")
    with pytest.raises(StateError, match="decommissioned"):
        defrost.update_schedule(dconn, parked["id"], weekday="tuesday", enabled=True)
    # Rewording the parked pattern is still history-keeping, not a run.
    reworded = defrost.update_schedule(dconn, parked["id"], note="History")
    assert reworded["changed"] == ["note"]


def test_note_refuses_invisible_and_lookalike_text(dconn: sqlite3.Connection) -> None:
    for bad_note in ("Coil\u200bA", "Coil\u00adA", "\u212aevin coil"):
        with pytest.raises(ValidationError, match="defrost note"):
            _schedule(dconn, note=bad_note)
    # Genuine non-ASCII wording still records.
    created = _schedule(dconn, note="ملف أ")
    assert created["note"] == "ملف أ"
    # A hand-restored invisible note reads back incoherent, not canonical.
    dconn.execute(
        "UPDATE chamber_defrost_schedules SET note = ? WHERE id = ?",
        ("Coil\u200bA", created["id"]),
    )
    dconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        defrost.get_schedule(dconn, created["id"])


def test_guards_already_sound(dconn: sqlite3.Connection) -> None:
    created = _schedule(dconn)
    # Hostile and lookalike actors are refused before any write,
    # including on a no-op update.
    with pytest.raises(ValidationError, match="actor"):
        defrost.update_schedule(dconn, created["id"], actor="\u212aevin")
    with pytest.raises(ValidationError, match="actor"):
        _schedule(dconn, weekday="tuesday", actor="ops\u202e")
    assert len(defrost.list_schedules(dconn)) == 1
    # Huge ids are typed, never a raw sqlite OverflowError.
    with pytest.raises(ValidationError, match="schedule id"):
        defrost.get_schedule(dconn, 10**30)
