"""Service tests for dock doors, carriers, appointments, and reports."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, dock_reports, sites
from frostline.dock_schema import apply_dock_schema
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)

DAY = "2026-12-20"


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-2", kind="outbound", site_code="MAIN")
    dock.create_door(conn, code="DOCK-3", kind="both")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    dock.create_carrier(conn, code="SLOWBOAT", name="Slow Boat Co")
    yield conn


def book(
    conn: sqlite3.Connection,
    *,
    door: str = "DOCK-1",
    carrier: str = "FASTHAUL",
    kind: str = "receive",
    start: str = f"{DAY}T08:00:00Z",
    end: str = f"{DAY}T10:00:00Z",
    **kwargs: object,
) -> dict:
    return dock.book_appointment(
        conn,
        door_code=door,
        carrier_code=carrier,
        kind=kind,
        window_start=start,
        window_end=end,
        **kwargs,  # type: ignore[arg-type]
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    # Simulate a pre-migration database by dropping the dock tables
    # the current schema may already have created.
    for table in ("dock_appointments", "dock_carriers", "dock_doors"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        dock_reports.list_doors(conn)
    apply_dock_schema(conn)
    apply_dock_schema(conn)  # idempotent
    assert dock_reports.list_doors(conn) == []
    conn.execute("DROP TABLE dock_appointments")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_dock_schema(conn)


def test_create_door_and_carrier_defaults_and_duplicates(
    dconn: sqlite3.Connection,
) -> None:
    door = dock.get_door(dconn, "dock-1")
    assert door["code"] == "DOCK-1"
    assert door["site_code"] == "MAIN"
    assert door["kind"] == "inbound"
    assert door["status"] == "active"
    with pytest.raises(ConflictError):
        dock.create_door(dconn, code="DOCK-1")
    with pytest.raises(NotFoundError):
        dock.create_door(dconn, code="DOCK-9", site_code="NOWHERE")
    with pytest.raises(ConflictError):
        dock.create_carrier(dconn, code="FASTHAUL", name="Again")
    with pytest.raises(ValidationError):
        dock.create_carrier(dconn, code="BADMAIL", name="Bad", contact_email="not-an-email")
    carrier = dock.get_carrier(dconn, "FASTHAUL")
    assert carrier["status"] == "active"


def test_book_happy_path_numbering_and_reference(dconn: sqlite3.Connection) -> None:
    first = book(
        dconn,
        reference_kind="receipt",
        reference_code="rcv-1001",
        detention_rate_cents_per_minute=85,
    )
    assert first["number"].endswith("-0001")
    assert first["number"].startswith("APT-")
    assert first["status"] == "booked"
    assert first["window_minutes"] == 120
    assert first["reference_code"] == "RCV-1001"
    assert first["arrival_variance_minutes"] is None
    second = book(dconn, start=f"{DAY}T10:00:00Z", end=f"{DAY}T11:00:00Z")
    assert second["number"].endswith("-0002")


def test_adjacent_windows_share_door_but_overlap_conflicts(
    dconn: sqlite3.Connection,
) -> None:
    book(dconn)
    # Adjacency on both sides is clean.
    book(dconn, start=f"{DAY}T06:00:00Z", end=f"{DAY}T08:00:00Z")
    book(dconn, start=f"{DAY}T10:00:00Z", end=f"{DAY}T12:00:00Z")
    with pytest.raises(ConflictError, match="already booked"):
        book(dconn, start=f"{DAY}T09:00:00Z", end=f"{DAY}T11:00:00Z")
    with pytest.raises(ConflictError, match="already booked"):
        book(dconn, start=f"{DAY}T07:00:00Z", end=f"{DAY}T08:30:00Z")
    with pytest.raises(ConflictError, match="already booked"):
        book(dconn, start=f"{DAY}T08:30:00Z", end=f"{DAY}T09:30:00Z")
    # Another door at the same time is fine.
    other = book(dconn, door="DOCK-3")
    assert other["door_code"] == "DOCK-3"


def test_cancelled_and_no_show_free_the_door(dconn: sqlite3.Connection) -> None:
    first = book(dconn)
    dock.cancel(dconn, first["number"], reason="carrier rescheduled")
    replacement = book(dconn)
    assert replacement["status"] == "booked"
    dock.mark_no_show(dconn, replacement["number"], as_of=f"{DAY}T10:30:00Z")
    again = book(dconn)
    assert again["status"] == "booked"


def test_checked_in_and_loading_still_hold_the_door(dconn: sqlite3.Connection) -> None:
    first = book(dconn)
    dock.check_in(dconn, first["number"], arrived_at=f"{DAY}T08:05:00Z")
    with pytest.raises(ConflictError):
        book(dconn, start=f"{DAY}T09:00:00Z", end=f"{DAY}T11:00:00Z")
    dock.start_loading(dconn, first["number"], started_at=f"{DAY}T08:10:00Z")
    with pytest.raises(ConflictError):
        book(dconn, start=f"{DAY}T09:00:00Z", end=f"{DAY}T11:00:00Z")
    dock.complete(dconn, first["number"], departed_at=f"{DAY}T09:45:00Z")
    freed = book(dconn, start=f"{DAY}T09:00:00Z", end=f"{DAY}T11:00:00Z")
    assert freed["status"] == "booked"


def test_door_kind_must_suit_appointment(dconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="inbound"):
        book(dconn, door="DOCK-1", kind="ship")
    with pytest.raises(ValidationError, match="outbound"):
        book(dconn, door="DOCK-2", kind="receive")
    assert book(dconn, door="DOCK-2", kind="ship")["kind"] == "ship"
    assert (
        book(dconn, door="DOCK-3", kind="ship", start=f"{DAY}T12:00:00Z", end=f"{DAY}T13:00:00Z")[
            "kind"
        ]
        == "ship"
    )


def test_window_validation(dconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="must be after"):
        book(dconn, start=f"{DAY}T10:00:00Z", end=f"{DAY}T10:00:00Z")
    with pytest.raises(ValidationError, match="timezone"):
        book(dconn, start=f"{DAY}T08:00:00", end=f"{DAY}T10:00:00")
    with pytest.raises(ValidationError, match="reference code is required"):
        book(dconn, reference_kind="receipt")
    with pytest.raises(ValidationError, match="reference kind is required"):
        book(dconn, reference_code="RCV-1")
    with pytest.raises(ValidationError):
        book(dconn, detention_rate_cents_per_minute=-1)
    with pytest.raises(NotFoundError):
        book(dconn, door="DOCK-99")
    with pytest.raises(NotFoundError):
        book(dconn, carrier="NOBODY")


def test_maintenance_retired_and_suspended_block_booking(
    dconn: sqlite3.Connection,
) -> None:
    dock.set_door_status(dconn, "DOCK-3", status="maintenance")
    with pytest.raises(StateError, match="maintenance"):
        book(dconn, door="DOCK-3")
    dock.set_door_status(dconn, "DOCK-3", status="active")
    assert book(dconn, door="DOCK-3")["status"] == "booked"
    dock.set_carrier_status(dconn, "SLOWBOAT", status="suspended")
    with pytest.raises(StateError, match="suspended"):
        book(dconn, carrier="SLOWBOAT", start=f"{DAY}T12:00:00Z", end=f"{DAY}T13:00:00Z")


def test_closed_site_door_takes_no_bookings(dconn: sqlite3.Connection) -> None:
    sites.create_site(dconn, code="OLD", name="Old store")
    dock.create_door(dconn, code="DOCK-OLD", site_code="OLD")
    sites.set_site_status(dconn, "OLD", "closed")
    with pytest.raises(StateError, match="closed site"):
        book(dconn, door="DOCK-OLD")
    with pytest.raises(StateError, match="closed"):
        dock.create_door(dconn, code="DOCK-OLDER", site_code="OLD")


def test_lifecycle_and_detention_settlement(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, detention_rate_cents_per_minute=85)
    number = appt["number"]
    with pytest.raises(StateError, match="cannot start loading"):
        dock.start_loading(dconn, number, started_at=f"{DAY}T08:10:00Z")
    checked = dock.check_in(dconn, number, arrived_at=f"{DAY}T08:20:00Z")
    assert checked["status"] == "checked_in"
    assert checked["arrival_variance_minutes"] == 20
    with pytest.raises(StateError, match="cannot check in"):
        dock.check_in(dconn, number, arrived_at=f"{DAY}T08:25:00Z")
    with pytest.raises(ValidationError, match="before arrival"):
        dock.start_loading(dconn, number, started_at=f"{DAY}T08:00:00Z")
    dock.start_loading(dconn, number, started_at=f"{DAY}T08:30:00Z")
    with pytest.raises(StateError, match="cannot cancel"):
        dock.cancel(dconn, number)
    done = dock.complete(dconn, number, departed_at=f"{DAY}T10:40:00Z")
    assert done["status"] == "completed"
    assert done["detention_minutes"] == 40
    assert done["detention_cents"] == 40 * 85
    assert done["detention"] == "USD 34.00"
    with pytest.raises(StateError, match="cannot complete"):
        dock.complete(dconn, number, departed_at=f"{DAY}T11:00:00Z")


def test_early_arrival_variance_and_no_detention(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, detention_rate_cents_per_minute=100)
    checked = dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T07:30:00Z")
    assert checked["arrival_variance_minutes"] == -30
    done = dock.complete(dconn, appt["number"], departed_at=f"{DAY}T09:15:00Z")
    assert done["detention_minutes"] == 0
    assert done["detention_cents"] == 0


def test_future_event_stamps_rejected(dconn: sqlite3.Connection) -> None:
    appt = book(dconn)
    with pytest.raises(ValidationError, match="in the future"):
        dock.check_in(dconn, appt["number"], arrived_at="2999-01-01T00:00:00Z")


def test_no_show_grace(dconn: sqlite3.Connection) -> None:
    appt = book(dconn)
    with pytest.raises(StateError, match="grace"):
        dock.mark_no_show(dconn, appt["number"], as_of=f"{DAY}T10:29:00Z")
    marked = dock.mark_no_show(dconn, appt["number"], as_of=f"{DAY}T10:30:00Z")
    assert marked["status"] == "no_show"
    with pytest.raises(StateError, match="cannot check in"):
        dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T10:35:00Z")


def test_retire_door_and_close_carrier_guards(dconn: sqlite3.Connection) -> None:
    appt = book(dconn)
    with pytest.raises(StateError, match="still holds"):
        dock.set_door_status(dconn, "DOCK-1", status="retired")
    with pytest.raises(StateError, match="still holds"):
        dock.set_carrier_status(dconn, "FASTHAUL", status="closed")
    dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T08:00:00Z")
    with pytest.raises(StateError, match="truck on it"):
        dock.set_door_status(dconn, "DOCK-1", status="maintenance")
    dock.complete(dconn, appt["number"], departed_at=f"{DAY}T09:00:00Z")
    retired = dock.set_door_status(dconn, "DOCK-1", status="retired")
    assert retired["status"] == "retired"
    assert retired["retired_at"]
    with pytest.raises(StateError, match="retired"):
        dock.set_door_status(dconn, "DOCK-1", status="active")
    closed = dock.set_carrier_status(dconn, "FASTHAUL", status="closed")
    assert closed["status"] == "closed"
    with pytest.raises(StateError, match="closed"):
        dock.set_carrier_status(dconn, "FASTHAUL", status="active")


def test_list_appointments_filters(dconn: sqlite3.Connection) -> None:
    book(dconn)
    book(dconn, door="DOCK-2", kind="ship", carrier="SLOWBOAT")
    book(dconn, start="2026-12-21T08:00:00Z", end="2026-12-21T09:00:00Z")
    assert len(dock_reports.list_appointments(dconn)) == 3
    assert len(dock_reports.list_appointments(dconn, on_date=DAY)) == 2
    assert len(dock_reports.list_appointments(dconn, carrier_code="slowboat")) == 1
    assert len(dock_reports.list_appointments(dconn, door_code="DOCK-2")) == 1
    assert dock_reports.list_appointments(dconn, status="completed") == []


def _completed(
    conn: sqlite3.Connection,
    *,
    carrier: str,
    start: str,
    end: str,
    arrived: str,
    departed: str,
    rate: int = 0,
    door: str = "DOCK-3",
    kind: str = "receive",
) -> dict:
    appt = book(
        conn,
        door=door,
        carrier=carrier,
        kind=kind,
        start=start,
        end=end,
        detention_rate_cents_per_minute=rate,
    )
    dock.check_in(conn, appt["number"], arrived_at=arrived)
    return dock.complete(conn, appt["number"], departed_at=departed)


def test_reports_utilization_punctuality_detention(dconn: sqlite3.Connection) -> None:
    # On time, detained 30 minutes at 50 cents.
    _completed(
        dconn,
        carrier="FASTHAUL",
        start=f"{DAY}T08:00:00Z",
        end=f"{DAY}T10:00:00Z",
        arrived=f"{DAY}T08:10:00Z",
        departed=f"{DAY}T10:30:00Z",
        rate=50,
    )
    # Late arrival (after window end), no detention rate.
    _completed(
        dconn,
        carrier="FASTHAUL",
        start=f"{DAY}T12:00:00Z",
        end=f"{DAY}T13:00:00Z",
        arrived=f"{DAY}T13:20:00Z",
        departed=f"{DAY}T13:50:00Z",
    )
    # Early arrival for the other carrier.
    _completed(
        dconn,
        carrier="SLOWBOAT",
        start=f"{DAY}T14:00:00Z",
        end=f"{DAY}T15:00:00Z",
        arrived=f"{DAY}T13:00:00Z",
        departed=f"{DAY}T14:40:00Z",
    )
    # A no-show and a cancellation on the same door.
    ghost = book(dconn, door="DOCK-3", start=f"{DAY}T16:00:00Z", end=f"{DAY}T17:00:00Z")
    dock.mark_no_show(dconn, ghost["number"], as_of=f"{DAY}T17:30:00Z")
    dropped = book(dconn, door="DOCK-3", start=f"{DAY}T18:00:00Z", end=f"{DAY}T19:00:00Z")
    dock.cancel(dconn, dropped["number"])

    utilization = dock_reports.door_utilization(dconn, since=DAY, until=DAY)
    assert utilization["period_minutes"] == 1440
    dock3 = next(d for d in utilization["doors"] if d["door_code"] == "DOCK-3")
    assert dock3["appointments"] == 5
    assert dock3["booked_minutes"] == 120 + 60 + 60
    assert dock3["occupied_minutes"] == 140 + 30 + 100
    assert dock3["no_shows"] == 1
    assert dock3["cancelled"] == 1
    assert dock3["booked_basis_points"] == 240 * 10_000 // 1440

    punctuality = dock_reports.carrier_punctuality(dconn, since=DAY, until=DAY)
    fast = next(c for c in punctuality["carriers"] if c["carrier_code"] == "FASTHAUL")
    assert fast["arrivals"] == 2
    assert fast["on_time"] == 1
    assert fast["late"] == 1
    assert fast["no_shows"] == 1
    assert fast["on_time_basis_points"] == 5000
    slow = next(c for c in punctuality["carriers"] if c["carrier_code"] == "SLOWBOAT")
    assert slow["early"] == 1
    assert slow["on_time_basis_points"] == 0

    detention = dock_reports.detention_totals(dconn, since=DAY, until=DAY)
    # 30 detained minutes at 50 cents, plus 50 at a zero rate.
    assert detention["total_detention_minutes"] == 80
    assert detention["total_detention_cents"] == 1500
    assert detention["total_detention"] == "USD 15.00"
    fast_det = next(c for c in detention["carriers"] if c["carrier_code"] == "FASTHAUL")
    assert fast_det["completed"] == 2
    assert fast_det["detained"] == 2

    with pytest.raises(ValidationError, match="before since"):
        dock_reports.door_utilization(dconn, since="2026-12-21", until=DAY)


def test_audit_trail_recorded(dconn: sqlite3.Connection) -> None:
    appt = book(dconn, actor="sam")
    dock.check_in(dconn, appt["number"], arrived_at=f"{DAY}T08:00:00Z", actor="sam")
    rows = dconn.execute(
        "SELECT action, actor FROM audit_log WHERE entity = 'dock_appointment' ORDER BY id"
    ).fetchall()
    assert [row["action"] for row in rows] == [
        "dock.appointment.book",
        "dock.appointment.check_in",
    ]
    assert all(row["actor"] == "sam" for row in rows)
