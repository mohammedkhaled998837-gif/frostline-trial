"""Adversarial review round 30: blackouts and dock enforcement."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import blackout, dock, sites
from frostline.blackout_schema import apply_blackout_schema
from frostline.dock_schema import apply_dock_schema
from frostline.errors import ConflictError, DatabaseError, StateError, ValidationError

DAY = "2026-12-28"


@pytest.fixture()
def bconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    apply_blackout_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="both", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    yield conn


def _blackout(conn: sqlite3.Connection, **overrides: object) -> dict:
    values: dict[str, object] = {
        "door": "DOCK-1",
        "start": f"{DAY}T06:00:00Z",
        "end": f"{DAY}T18:00:00Z",
        "reason": "Seal replacement",
        "actor": "ops",
    }
    values.update(overrides)
    door = values.pop("door")
    start = values.pop("start")
    end = values.pop("end")
    reason = values.pop("reason")
    return blackout.create_blackout(conn, door, start, end, reason, **values)  # type: ignore[arg-type]


def _book(conn: sqlite3.Connection, start: str, end: str, door: str = "DOCK-1") -> dict:
    return dock.book_appointment(
        conn,
        door_code=door,
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=start,
        window_end=end,
    )


def _raw_blackout(conn: sqlite3.Connection, start: str, end: str, reason: str = "Overlap") -> None:
    conn.execute(
        "INSERT INTO dock_door_blackouts (door_code, starts_at, ends_at, reason, "
        "status, created_at, created_by, updated_at, updated_by) VALUES "
        "('DOCK-1', ?, ?, ?, 'active', '2026-12-26T00:00:00Z', 'ops', "
        "'2026-12-26T00:00:00Z', 'ops')",
        (start, end, reason),
    )
    conn.commit()


def test_booking_into_blackout_is_refused(bconn: sqlite3.Connection) -> None:
    _blackout(bconn)
    with pytest.raises(ConflictError, match=r"blacked out.*Seal replacement"):
        _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    with pytest.raises(ConflictError, match="blacked out"):
        _book(bconn, f"{DAY}T05:00:00Z", f"{DAY}T06:00:01Z")
    # Nothing was stored or audited for the refused bookings.
    assert bconn.execute("SELECT COUNT(*) FROM dock_appointments").fetchone()[0] == 0
    # Touching the window, and the other door, share cleanly.
    assert _book(bconn, f"{DAY}T18:00:00Z", f"{DAY}T20:00:00Z")["number"]
    assert _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z", door="DOCK-2")["number"]


def test_cancelled_blackout_and_missing_table_do_not_block_booking(
    bconn: sqlite3.Connection,
) -> None:
    created = _blackout(bconn)
    blackout.cancel_blackout(bconn, created["id"], actor="ops")
    assert _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")["number"]
    # A database from before the blackouts migration still books.
    bconn.execute("DROP TABLE dock_door_blackouts")
    bconn.commit()
    assert _book(bconn, f"{DAY}T12:00:00Z", f"{DAY}T13:00:00Z")["number"]


def test_corrupt_blackout_blocks_booking_fail_closed(bconn: sqlite3.Connection) -> None:
    _raw_blackout(bconn, f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z", reason="Seal  replacement")
    with pytest.raises(DatabaseError, match="incoherent"):
        _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    assert bconn.execute("SELECT COUNT(*) FROM dock_appointments").fetchone()[0] == 0


def test_huge_blackout_id_is_typed(bconn: sqlite3.Connection) -> None:
    for call in (
        lambda: blackout.get_blackout(bconn, 10**30),
        lambda: blackout.update_blackout(bconn, 10**30, reason="Again"),
        lambda: blackout.cancel_blackout(bconn, 10**30),
    ):
        with pytest.raises(ValidationError, match="blackout id"):
            call()


def test_calendar_edge_timestamps_are_typed(bconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="outside the representable calendar"):
        _blackout(
            bconn,
            start="9999-12-31T23:00:00-02:00",
            end="9999-12-31T23:30:00-02:00",
        )
    with pytest.raises(ValidationError, match="at"):
        blackout.check_blackout(bconn, "DOCK-1", "0001-01-01T00:30:00+02:00")
    _raw_blackout(bconn, "9999-12-31T23:00:00-02:00", "9999-12-31T23:30:00-02:00", "Edge")
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.list_blackouts(bconn)


def test_overlapping_active_blackouts_are_incoherent(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn)
    _raw_blackout(bconn, f"{DAY}T12:00:00Z", f"{DAY}T20:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.list_blackouts(bconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.check_blackout(bconn, "DOCK-1", f"{DAY}T13:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.get_blackout(bconn, created["id"])
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.update_blackout(bconn, created["id"], reason="Reworded")
    with pytest.raises(DatabaseError, match="incoherent"):
        _book(bconn, f"{DAY}T21:00:00Z", f"{DAY}T22:00:00Z")


def test_cancellation_stamps_must_agree(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn)
    blackout.cancel_blackout(bconn, created["id"], actor="ops")
    bconn.execute(
        "UPDATE dock_door_blackouts SET cancelled_at = '2999-01-01T00:00:00Z' WHERE id = ?",
        (created["id"],),
    )
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.get_blackout(bconn, created["id"])
    bconn.execute(
        "UPDATE dock_door_blackouts SET cancelled_at = updated_at, "
        "cancelled_by = 'someone-else' WHERE id = ?",
        (created["id"],),
    )
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.get_blackout(bconn, created["id"])


def test_corrupt_appointment_window_fails_closed(bconn: sqlite3.Connection) -> None:
    _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    bconn.execute("UPDATE dock_appointments SET window_start = 'garbage', window_end = 'zzzz'")
    bconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        blackout.check_window(bconn, "DOCK-1", f"{DAY}T06:00:00Z", f"{DAY}T18:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        _blackout(bconn)
    assert blackout.list_blackouts(bconn) == []


def test_reason_only_update_reports_booked_conflicts(bconn: sqlite3.Connection) -> None:
    booked = _book(bconn, f"{DAY}T08:00:00Z", f"{DAY}T10:00:00Z")
    created = _blackout(bconn, allow_booked=True)
    reworded = blackout.update_blackout(bconn, created["id"], reason="Seal work")
    assert [entry["number"] for entry in reworded["appointment_conflicts"]] == [booked["number"]]
    unchanged = blackout.update_blackout(bconn, created["id"], reason="Seal work")
    assert unchanged["changed"] == []
    assert [entry["number"] for entry in unchanged["appointment_conflicts"]] == [booked["number"]]


def test_retired_door_reword_allowed_move_refused(bconn: sqlite3.Connection) -> None:
    created = _blackout(bconn)
    dock.set_door_status(bconn, "DOCK-1", status="retired")
    reworded = blackout.update_blackout(bconn, created["id"], reason="Seal work")
    assert reworded["reason"] == "Seal work"
    with pytest.raises(StateError, match="retired"):
        blackout.update_blackout(bconn, created["id"], ends_at=f"{DAY}T20:00:00Z")
    assert blackout.cancel_blackout(bconn, created["id"])["status"] == "cancelled"
    # A lookalike actor is judged even on the idempotent second cancel.
    with pytest.raises(ValidationError, match="lookalike"):
        blackout.cancel_blackout(bconn, created["id"], actor="Kevin")  # noqa: RUF001
