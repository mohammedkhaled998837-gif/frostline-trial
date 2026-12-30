"""Service tests for yard spots, vehicles, stays, and reefer checks."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import dock, sites, yard
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.yard_schema import apply_yard_schema

DAY = "2026-12-20"


@pytest.fixture()
def yconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_yard_schema(conn)
    sites.create_site(conn, code="MAIN", name="Main cold store")
    dock.create_door(conn, code="DOCK-1", kind="both", site_code="MAIN")
    dock.create_carrier(conn, code="FASTHAUL", name="Fast Haul Ltd")
    dock.create_carrier(conn, code="SLOWBOAT", name="Slow Boat Co")
    yard.create_spot(conn, code="YARD-01", kind="trailer", site_code="MAIN")
    yard.create_spot(conn, code="YARD-02", kind="trailer")
    yard.create_spot(conn, code="BOX-01", kind="container")
    yard.create_spot(conn, code="PLUG-01", kind="reefer_plug")
    yard.create_spot(conn, code="PLUG-02", kind="reefer_plug")
    yard.create_vehicle(conn, plate="TRK-100", kind="trailer", carrier_code="FASTHAUL")
    yard.create_vehicle(
        conn,
        plate="RFR-200",
        kind="reefer_trailer",
        carrier_code="FASTHAUL",
        reefer_setpoint_milli=-18_500,
    )
    yard.create_vehicle(conn, plate="BOX-300", kind="container")
    yield conn


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "yard_temp_checks",
        "yard_moves",
        "yard_stays",
        "yard_vehicles",
        "yard_spots",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        yard.list_spots(conn)
    apply_yard_schema(conn)
    apply_yard_schema(conn)  # idempotent
    assert yard.list_spots(conn) == []
    conn.execute("DROP TABLE yard_moves")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_yard_schema(conn)


def test_registry_defaults_duplicates_and_setpoint_rules(
    yconn: sqlite3.Connection,
) -> None:
    spot = yard.get_spot(yconn, "plug-01")
    assert spot["kind"] == "reefer_plug"
    assert spot["occupied"] is False
    vehicle = yard.get_vehicle(yconn, "rfr-200")
    assert vehicle["reefer"] is True
    assert vehicle["reefer_setpoint"] == "-18.5C"
    assert vehicle["tolerance_milli"] == 2_000
    assert vehicle["parked"] is False
    with pytest.raises(ConflictError):
        yard.create_spot(yconn, code="YARD-01")
    with pytest.raises(ConflictError):
        yard.create_vehicle(yconn, plate="TRK-100")
    with pytest.raises(ValidationError, match="needs a setpoint"):
        yard.create_vehicle(yconn, plate="RFR-201", kind="reefer_container")
    with pytest.raises(ValidationError, match="cannot carry a reefer setpoint"):
        yard.create_vehicle(yconn, plate="TRK-101", reefer_setpoint_milli=-5_000)
    with pytest.raises(NotFoundError):
        yard.create_vehicle(yconn, plate="TRK-102", carrier_code="NOPE")
    with pytest.raises(ValidationError):
        yard.create_vehicle(
            yconn,
            plate="RFR-202",
            kind="reefer_trailer",
            reefer_setpoint_milli=-18_000,
            tolerance_milli=-1,
        )


def test_check_in_move_check_out_lifecycle(yconn: sqlite3.Connection) -> None:
    stay = yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    assert stay["status"] == "parked"
    assert stay["spot_code"] == "YARD-01"
    assert yard.get_spot(yconn, "YARD-01")["parked_plate"] == "TRK-100"
    assert yard.get_vehicle(yconn, "TRK-100")["parked"] is True
    with pytest.raises(ConflictError, match="already parked"):
        yard.check_in(yconn, "TRK-100", "YARD-02", at=f"{DAY}T09:00:00Z")
    yard.create_vehicle(yconn, plate="TRK-101", carrier_code="SLOWBOAT")
    with pytest.raises(ConflictError, match="already holds"):
        yard.check_in(yconn, "TRK-101", "YARD-01", at=f"{DAY}T09:00:00Z")
    moved = yard.move_vehicle(yconn, "TRK-100", "YARD-02", at=f"{DAY}T10:30:00Z")
    assert moved["spot_code"] == "YARD-02"
    assert yard.get_spot(yconn, "YARD-01")["occupied"] is False
    with pytest.raises(ValidationError, match="already on spot"):
        yard.move_vehicle(yconn, "TRK-100", "YARD-02", at=f"{DAY}T11:00:00Z")
    with pytest.raises(ValidationError, match="previous event"):
        yard.move_vehicle(yconn, "TRK-100", "YARD-01", at=f"{DAY}T10:00:00Z")
    departed = yard.check_out(yconn, "TRK-100", at=f"{DAY}T14:00:00Z")
    assert departed["status"] == "departed"
    assert departed["dwell_minutes"] == 360
    with pytest.raises(StateError, match="not parked"):
        yard.check_out(yconn, "TRK-100", at=f"{DAY}T15:00:00Z")
    moves = yconn.execute("SELECT kind, moved_at FROM yard_moves ORDER BY id").fetchall()
    assert [row["kind"] for row in moves] == ["check_in", "move", "check_out"]
    # The spot and vehicle are both free for a fresh stay.
    again = yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T16:00:00Z")
    assert again["id"] != stay["id"]


def test_spot_kind_compatibility_and_plugs(yconn: sqlite3.Connection) -> None:
    with pytest.raises(StateError, match="does not belong"):
        yard.check_in(yconn, "TRK-100", "PLUG-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(StateError, match="does not belong"):
        yard.check_in(yconn, "BOX-300", "YARD-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(StateError, match="does not belong"):
        yard.check_in(yconn, "RFR-200", "BOX-01", at=f"{DAY}T08:00:00Z")
    # A reefer may park unplugged on a plain trailer spot.
    stay = yard.check_in(yconn, "RFR-200", "YARD-01", at=f"{DAY}T08:00:00Z")
    assert stay["plugged"] is False
    report = yard.occupancy_report(yconn)
    assert report["reefers_unplugged"] == 1
    assert report["plugs_occupied"] == 0
    yard.move_vehicle(yconn, "RFR-200", "PLUG-01", at=f"{DAY}T09:00:00Z")
    report = yard.occupancy_report(yconn)
    assert report["reefers_unplugged"] == 0
    assert report["plugs_occupied"] == 1
    assert report["plugs_free"] == 1
    assert report["plug_occupancy_bp"] == 5_000


def test_status_guards(yconn: sqlite3.Connection) -> None:
    yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(StateError, match="parked on it"):
        yard.set_spot_status(yconn, "YARD-01", status="maintenance")
    with pytest.raises(StateError, match="parked on"):
        yard.set_vehicle_status(yconn, "TRK-100", status="retired")
    yard.check_out(yconn, "TRK-100", at=f"{DAY}T09:00:00Z")
    yard.set_spot_status(yconn, "YARD-01", status="maintenance")
    with pytest.raises(StateError, match="maintenance"):
        yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T10:00:00Z")
    yard.set_vehicle_status(yconn, "TRK-100", status="maintenance")
    with pytest.raises(StateError, match="cannot check in"):
        yard.check_in(yconn, "TRK-100", "YARD-02", at=f"{DAY}T10:00:00Z")
    yard.set_spot_status(yconn, "YARD-01", status="retired")
    with pytest.raises(StateError, match="retired"):
        yard.set_spot_status(yconn, "YARD-01", status="active")
    # Same-status is an idempotent no-op, even when terminal.
    assert yard.set_spot_status(yconn, "YARD-01", status="retired")["status"] == "retired"


def test_appointment_link_and_carrier_agreement(yconn: sqlite3.Connection) -> None:
    booked = dock.book_appointment(
        yconn,
        door_code="DOCK-1",
        carrier_code="FASTHAUL",
        kind="receive",
        window_start=f"{DAY}T12:00:00Z",
        window_end=f"{DAY}T14:00:00Z",
    )
    other = dock.book_appointment(
        yconn,
        door_code="DOCK-1",
        carrier_code="SLOWBOAT",
        kind="ship",
        window_start=f"{DAY}T15:00:00Z",
        window_end=f"{DAY}T16:00:00Z",
    )
    with pytest.raises(ConflictError, match="another carrier"):
        yard.check_in(
            yconn,
            "TRK-100",
            "YARD-01",
            at=f"{DAY}T08:00:00Z",
            appointment_number=other["number"],
        )
    stay = yard.check_in(
        yconn,
        "TRK-100",
        "YARD-01",
        at=f"{DAY}T08:00:00Z",
        appointment_number=booked["number"],
    )
    assert stay["appointment_number"] == booked["number"]
    unlinked = yard.link_appointment(yconn, "TRK-100", None)
    assert unlinked["appointment_number"] == ""
    relinked = yard.link_appointment(yconn, "TRK-100", booked["number"])
    assert relinked["appointment_number"] == booked["number"]
    dock.cancel(yconn, booked["number"])
    with pytest.raises(StateError, match="cancelled"):
        yard.link_appointment(yconn, "TRK-100", booked["number"])
    with pytest.raises(NotFoundError):
        yard.link_appointment(yconn, "TRK-100", "APT-2026-9999")


def test_temp_checks_and_excursions(yconn: sqlite3.Connection) -> None:
    yard.check_in(yconn, "RFR-200", "PLUG-01", at=f"{DAY}T08:00:00Z")
    ok = yard.record_temp_check(yconn, "RFR-200", temp_milli=-17_900, at=f"{DAY}T09:00:00Z")
    assert ok["deviation_milli"] == 600
    assert ok["excursion"] is False
    edge = yard.record_temp_check(yconn, "RFR-200", temp_milli=-16_500, at=f"{DAY}T10:00:00Z")
    assert edge["deviation_milli"] == 2_000
    assert edge["excursion"] is False  # exactly at tolerance still passes
    warm = yard.record_temp_check(yconn, "RFR-200", temp_milli=-16_499, at=f"{DAY}T11:00:00Z")
    assert warm["excursion"] is True
    cold = yard.record_temp_check(yconn, "RFR-200", temp_milli=-21_000, at=f"{DAY}T12:00:00Z")
    assert cold["excursion"] is True  # too cold is also an excursion
    with pytest.raises(ValidationError, match="previous event"):
        yard.record_temp_check(yconn, "RFR-200", temp_milli=-18_000, at=f"{DAY}T07:00:00Z")
    # Setpoint changes never rewrite recorded checks.
    yard.update_setpoint(yconn, "RFR-200", reefer_setpoint_milli=-20_000)
    rows = yconn.execute(
        "SELECT setpoint_milli, excursion FROM yard_temp_checks ORDER BY id"
    ).fetchall()
    assert [row["setpoint_milli"] for row in rows] == [-18_500] * 4
    assert [row["excursion"] for row in rows] == [0, 0, 1, 1]
    yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    with pytest.raises(StateError, match="not a reefer"):
        yard.record_temp_check(yconn, "TRK-100", temp_milli=-18_000, at=f"{DAY}T09:00:00Z")
    with pytest.raises(StateError, match="not a reefer"):
        yard.update_setpoint(yconn, "TRK-100", reefer_setpoint_milli=-18_000)


def test_dwell_and_reefer_reports(yconn: sqlite3.Connection) -> None:
    yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00Z")
    yard.check_out(yconn, "TRK-100", at=f"{DAY}T11:00:00Z")
    yard.check_in(yconn, "RFR-200", "PLUG-01", at=f"{DAY}T08:00:00Z")
    yard.record_temp_check(yconn, "RFR-200", temp_milli=-15_000, at=f"{DAY}T09:00:00Z")
    dwell = yard.dwell_report(
        yconn, since=f"{DAY}T00:00:00Z", until=f"{DAY}T23:59:59Z", as_of=f"{DAY}T20:00:00Z"
    )
    assert dwell["parked_count"] == 1
    assert dwell["parked"][0]["plate"] == "RFR-200"
    assert dwell["parked"][0]["dwell_minutes"] == 720
    assert dwell["departed_count"] == 1
    assert dwell["departed_avg_minutes"] == 180
    assert dwell["by_carrier"][0]["carrier_code"] == "FASTHAUL"
    reefer = yard.reefer_report(yconn, as_of=f"{DAY}T20:00:00Z", stale_minutes=240)
    assert reefer["parked_count"] == 1
    assert reefer["checks"] == 1
    assert reefer["excursions"] == 1
    assert reefer["excursion_bp"] == 10_000
    assert reefer["stale_count"] == 1  # last check 11 hours before as_of
    assert reefer["parked_reefers"][0]["minutes_since_check"] == 660
    fresh = yard.reefer_report(yconn, as_of=f"{DAY}T10:00:00Z", stale_minutes=240)
    assert fresh["stale_count"] == 0


def test_future_timestamps_rejected(yconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="future"):
        yard.check_in(yconn, "TRK-100", "YARD-01", at="2999-01-01T00:00:00Z")
    with pytest.raises(ValidationError):
        yard.check_in(yconn, "TRK-100", "YARD-01", at=f"{DAY}T08:00:00")  # naive


def test_audit_trail(yconn: sqlite3.Connection) -> None:
    yard.check_in(yconn, "RFR-200", "PLUG-01", at=f"{DAY}T08:00:00Z", actor="gate")
    yard.record_temp_check(yconn, "RFR-200", temp_milli=-15_000, at=f"{DAY}T09:00:00Z")
    yard.check_out(yconn, "RFR-200", at=f"{DAY}T10:00:00Z")
    actions = [
        row["action"]
        for row in yconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'yard_vehicle' "
            "AND entity_id = 'RFR-200' ORDER BY id"
        )
    ]
    assert actions == [
        "yard.vehicle.create",
        "yard.check_in",
        "yard.temp_check",
        "yard.check_out",
    ]
