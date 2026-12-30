"""Adversarial review tests for dock door maintenance windows (round 34)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, doormaint, sites
from frostline.dock_schema import apply_dock_schema
from frostline.doormaint_schema import apply_doormaint_schema
from frostline.errors import ConflictError, DatabaseError, ValidationError

DAY = "2026-12-28"


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    apply_doormaint_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    yield conn


def _window(conn: sqlite3.Connection, **kwargs: object) -> dict:
    return doormaint.create_window(
        conn,
        "DOCK-1",
        f"{DAY}T06:00:00Z",
        f"{DAY}T18:00:00Z",
        "Leveller overhaul",
        actor="ops",
        **kwargs,  # type: ignore[arg-type]
    )


def _hand_row(
    conn: sqlite3.Connection,
    *,
    window_id: int,
    door: str = "DOCK-1",
    start: str = f"{DAY}T12:00:00Z",
    end: str = f"{DAY}T20:00:00Z",
) -> None:
    conn.execute(
        "INSERT INTO dock_door_maintenance_windows (id, door_code, starts_at, ends_at, "
        "work, contractor, work_order, status, created_at, created_by, updated_at, "
        "updated_by, closed_at, closed_by) VALUES (?, ?, ?, ?, 'Hand restored', '', '', "
        "'scheduled', '2026-12-01T00:00:00Z', 'ops', '2026-12-01T00:00:00Z', 'ops', '', '')",
        (window_id, door, start, end),
    )
    conn.commit()


def test_closing_repairs_an_overlapping_scheduled_set(mconn: sqlite3.Connection) -> None:
    created = _window(mconn)
    # A hand-restored second scheduled window overlaps the first: the
    # set is incoherent for reads and booking, but closing one window
    # is the repair path and must not be trapped by the set judgement.
    _hand_row(mconn, window_id=900)
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T09:00:00Z")
    cancelled = doormaint.cancel_window(mconn, 900, actor="ops")
    assert cancelled["status"] == "cancelled"
    assert cancelled["changed"] == ["status"]
    # With the overlap closed away the door answers again.
    assert (
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T09:00:00Z")["under_maintenance"]
        is True
    )
    assert doormaint.get_window(mconn, created["id"])["status"] == "scheduled"


def test_booking_refusal_judges_its_bounds(mconn: sqlite3.Connection) -> None:
    _window(mconn)
    # 19:00+02:00 is 17:00Z, inside the 06:00-18:00Z window; a raw
    # text comparison against the stored UTC bounds would miss it.
    with pytest.raises(ConflictError, match="under maintenance"):
        doormaint.refuse_if_under_maintenance(
            mconn, "dock-1", f"{DAY}T19:00:00+02:00", f"{DAY}T20:00:00+02:00"
        )
    # Touching the end in offset form still books cleanly.
    doormaint.refuse_if_under_maintenance(
        mconn, "DOCK-1", f"{DAY}T20:00:00+02:00", f"{DAY}T21:00:00+02:00"
    )
    with pytest.raises(ValidationError, match="must be after"):
        doormaint.refuse_if_under_maintenance(
            mconn, "DOCK-1", f"{DAY}T18:00:00Z", f"{DAY}T06:00:00Z"
        )
    with pytest.raises(ValidationError, match="door code"):
        doormaint.refuse_if_under_maintenance(
            mconn, "bad door!", f"{DAY}T06:00:00Z", f"{DAY}T07:00:00Z"
        )


def test_stored_nonpositive_id_is_incoherent(mconn: sqlite3.Connection) -> None:
    # A hand-restored row can carry a negative id; presenting it would
    # publish a window no get/update/close call can ever address,
    # because the id cleaner refuses non-positive ids.
    _hand_row(mconn, window_id=-5, start=f"{DAY}T06:00:00Z", end=f"{DAY}T18:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.list_windows(mconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.check_maintenance(mconn, "DOCK-1", f"{DAY}T09:00:00Z")


def test_scheduled_window_with_closing_stamps_is_incoherent(
    mconn: sqlite3.Connection,
) -> None:
    created = _window(mconn)
    mconn.execute(
        "UPDATE dock_door_maintenance_windows SET closed_by = 'ops' WHERE id = ?",
        (created["id"],),
    )
    mconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        doormaint.get_window(mconn, created["id"])


def test_hostile_actor_refused_even_on_noop_close(mconn: sqlite3.Connection) -> None:
    created = _window(mconn)
    doormaint.complete_window(mconn, created["id"], actor="ops")
    with pytest.raises(ValidationError, match="actor"):
        doormaint.complete_window(mconn, created["id"], actor="op\u202es")
    # Genuine non-ASCII work text still records.
    arabic = doormaint.create_window(
        mconn,
        "DOCK-1",
        f"{DAY}T18:00:00Z",
        f"{DAY}T20:00:00Z",
        "صيانة الباب",
        actor="ops",
    )
    assert arabic["work"] == "صيانة الباب"
