"""Review round 59: door and sensor fences wired in.

Rounds 57-58 wired the credit/customer, supplier quality, and
quarantine fences into their operating transactions; the dock door
access and sensor fences were still consulted nowhere. Booking and
check-in now consult the door fence beside the blackout and
maintenance fences, and reading recording consults the sensor
fence, each inside its transaction before any write.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from chambers_helpers import make_chamber, make_sensor, read
from frostline import chambers_monitoring, dock, dock_reports, doorhold, sensorhold, sites
from frostline.dock_schema import apply_dock_schema
from frostline.doorhold_schema import apply_doorhold_schema
from frostline.errors import StateError
from frostline.sensorhold_schema import apply_sensorhold_schema

DAY = "2026-12-20"


@pytest.fixture()
def dconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_dock_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="inbound", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    yield conn


def _book(conn: sqlite3.Connection) -> dict:
    return dock.book_appointment(
        conn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T08:00:00Z",
        window_end=f"{DAY}T10:00:00Z",
    )


def test_door_hold_refuses_booking(dconn: sqlite3.Connection) -> None:
    apply_doorhold_schema(dconn)
    doorhold.place_hold(dconn, "DOCK-1", "Leveller plate cracked", actor="safety")
    with pytest.raises(StateError, match="hold"):
        _book(dconn)
    assert dock_reports.list_appointments(dconn) == []


def test_door_hold_refuses_check_in(dconn: sqlite3.Connection) -> None:
    appointment = _book(dconn)
    apply_doorhold_schema(dconn)
    doorhold.place_hold(dconn, "DOCK-1", "Leveller plate cracked", actor="safety")
    with pytest.raises(StateError, match="hold"):
        dock.check_in(dconn, appointment["number"], arrived_at=f"{DAY}T08:05:00Z")
    assert dock.get_appointment(dconn, appointment["number"])["status"] == "booked"


def test_released_door_hold_lets_booking_and_check_in_proceed(
    dconn: sqlite3.Connection,
) -> None:
    apply_doorhold_schema(dconn)
    hold = doorhold.place_hold(dconn, "DOCK-1", "Leveller plate cracked", actor="safety")
    doorhold.release_hold(dconn, hold["id"], actor="safety")
    appointment = _book(dconn)
    checked = dock.check_in(dconn, appointment["number"], arrived_at=f"{DAY}T08:05:00Z")
    assert checked["status"] == "checked_in"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    make_chamber(conn)
    make_sensor(conn, "FZ-01-S1")
    yield conn


def test_sensor_hold_refuses_reading(sconn: sqlite3.Connection) -> None:
    apply_sensorhold_schema(sconn)
    sensorhold.place_hold(sconn, "FZ-01-S1", "Drifting 2 degrees high", actor="quality")
    with pytest.raises(StateError, match="hold"):
        read(sconn, -21_000, f"{DAY}T00:00:00Z")
    assert chambers_monitoring.list_readings(sconn, sensor_code="FZ-01-S1") == []


def test_released_sensor_hold_lets_reading_proceed(
    sconn: sqlite3.Connection,
) -> None:
    apply_sensorhold_schema(sconn)
    hold = sensorhold.place_hold(sconn, "FZ-01-S1", "Drifting 2 degrees high", actor="quality")
    sensorhold.release_hold(sconn, hold["id"], actor="quality")
    result = read(sconn, -21_000, f"{DAY}T00:00:00Z")
    assert result["excursion_action"] == "none"
    assert len(chambers_monitoring.list_readings(sconn, sensor_code="FZ-01-S1")) == 1
