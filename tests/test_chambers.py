"""Service tests for chambers, sensors, and calibration."""

from __future__ import annotations

import sqlite3

import pytest

from chambers_helpers import T0, make_chamber, make_sensor, read
from frostline import chambers
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError

# ---------------------------------------------------------------------------
# Chambers
# ---------------------------------------------------------------------------


def test_create_and_get_chamber(conn: sqlite3.Connection) -> None:
    created = make_chamber(conn)
    assert created["code"] == "FZ-01"
    assert created["status"] == "active"
    assert created["temp_min"] == "-25.0C"
    assert created["temp_max"] == "-18.0C"
    assert created["target_temp"] == "-21.0C"
    fetched = chambers.get_chamber(conn, "fz-01")
    assert fetched["id"] == created["id"]
    audit_rows = conn.execute(
        "SELECT actor, action FROM audit_log WHERE entity = 'chamber'"
    ).fetchall()
    assert [(row["actor"], row["action"]) for row in audit_rows] == [("sam", "chamber.create")]


def test_create_chamber_duplicate_code_conflicts(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    with pytest.raises(ConflictError, match="already exists"):
        make_chamber(conn, code="fz-01")


@pytest.mark.parametrize(
    ("temp_min", "temp_max", "target"),
    [
        (-18_000, -25_000, -21_000),  # minimum above maximum
        (-25_000, -18_000, -26_000),  # target below band
        (-25_000, -18_000, -17_000),  # target above band
    ],
)
def test_create_chamber_rejects_bad_band(
    conn: sqlite3.Connection, temp_min: int, temp_max: int, target: int
) -> None:
    with pytest.raises(ValidationError):
        chambers.create_chamber(
            conn,
            code="FZ-01",
            name="Freezer",
            kind="freezer",
            temp_min_milli=temp_min,
            temp_max_milli=temp_max,
            target_milli=target,
        )


def test_create_chamber_rejects_bad_kind_code_and_name(conn: sqlite3.Connection) -> None:
    base = {
        "code": "FZ-01",
        "name": "Freezer",
        "kind": "freezer",
        "temp_min_milli": -25_000,
        "temp_max_milli": -18_000,
        "target_milli": -21_000,
    }
    with pytest.raises(ValidationError, match="kind"):
        chambers.create_chamber(conn, **{**base, "kind": "oven"})
    with pytest.raises(ValidationError, match="code"):
        chambers.create_chamber(conn, **{**base, "code": "has space"})
    with pytest.raises(ValidationError, match="name"):
        chambers.create_chamber(conn, **{**base, "name": "  "})


def test_get_missing_chamber(conn: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError, match="chamber not found"):
        chambers.get_chamber(conn, "NOPE-1")


def test_list_chambers_filters(conn: sqlite3.Connection) -> None:
    make_chamber(conn, "FZ-01")
    chambers.create_chamber(
        conn,
        code="CH-01",
        name="Chiller 1",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5_000,
        target_milli=2_000,
    )
    chambers.update_chamber(conn, "CH-01", status="maintenance")
    assert [c["code"] for c in chambers.list_chambers(conn)] == ["CH-01", "FZ-01"]
    assert [c["code"] for c in chambers.list_chambers(conn, kind="freezer")] == ["FZ-01"]
    assert [c["code"] for c in chambers.list_chambers(conn, status="maintenance")] == ["CH-01"]
    assert chambers.list_chambers(conn, kind="blast") == []
    with pytest.raises(ValidationError):
        chambers.list_chambers(conn, kind="oven")


def test_update_chamber_fields(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    updated = chambers.update_chamber(
        conn, "FZ-01", name="Freezer One", temp_max_milli=-17_000, status="maintenance"
    )
    assert updated["name"] == "Freezer One"
    assert updated["temp_max_milli"] == -17_000
    assert updated["status"] == "maintenance"
    reactivated = chambers.update_chamber(conn, "FZ-01", status="active")
    assert reactivated["status"] == "active"


def test_update_chamber_requires_a_field_and_valid_band(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    with pytest.raises(ValidationError, match="nothing to update"):
        chambers.update_chamber(conn, "FZ-01")
    with pytest.raises(ValidationError, match="target"):
        chambers.update_chamber(conn, "FZ-01", temp_max_milli=-22_000)


def test_decommission_guards(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    with pytest.raises(StateError, match="active sensor"):
        chambers.update_chamber(conn, "FZ-01", status="decommissioned")
    chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")
    done = chambers.update_chamber(conn, "FZ-01", status="decommissioned")
    assert done["status"] == "decommissioned"
    with pytest.raises(StateError, match="decommissioned"):
        chambers.update_chamber(conn, "FZ-01", name="New name")
    with pytest.raises(StateError, match="decommissioned"):
        chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-S2")


def test_decommission_blocked_by_unresolved_excursion(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -10_000, T0)
    read(conn, -20_000, "2026-12-20T01:00:00Z")
    chambers.set_sensor_status(conn, "FZ-01-S1", status="faulty")
    with pytest.raises(StateError, match="unresolved excursion"):
        chambers.update_chamber(conn, "FZ-01", status="decommissioned")


def test_chamber_summary_without_sensors(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    summary = chambers.chamber_summary(conn, "FZ-01")
    assert summary["sensor_count"] == 0
    assert summary["in_range"] is None
    assert summary["unresolved_excursion_count"] == 0
    assert summary["latest_readings"] == []


def test_chamber_summary_reflects_latest_readings(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    make_sensor(conn, "FZ-01-S2")
    read(conn, -20_000, T0)
    read(conn, -15_000, "2026-12-20T01:00:00Z", sensor="FZ-01-S2")
    summary = chambers.chamber_summary(conn, "FZ-01")
    assert summary["sensor_count"] == 2
    assert summary["active_sensor_count"] == 2
    assert summary["in_range"] is False
    assert summary["open_excursion_count"] == 1
    latest = {entry["sensor_code"]: entry for entry in summary["latest_readings"]}
    assert latest["FZ-01-S1"]["in_range"] is True
    assert latest["FZ-01-S1"]["latest_temp"] == "-20.0C"
    assert latest["FZ-01-S2"]["in_range"] is False


# ---------------------------------------------------------------------------
# Sensors and calibration
# ---------------------------------------------------------------------------


def test_add_and_list_sensors(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    sensor = make_sensor(conn)
    assert sensor["chamber_code"] == "FZ-01"
    assert sensor["status"] == "active"
    make_sensor(conn, "FZ-01-S2")
    chambers.set_sensor_status(conn, "FZ-01-S2", status="faulty")
    assert [s["code"] for s in chambers.list_sensors(conn, chamber_code="fz-01")] == [
        "FZ-01-S1",
        "FZ-01-S2",
    ]
    assert [s["code"] for s in chambers.list_sensors(conn, status="faulty")] == ["FZ-01-S2"]
    with pytest.raises(ConflictError):
        make_sensor(conn)
    with pytest.raises(NotFoundError):
        chambers.add_sensor(conn, chamber_code="NOPE", code="X-1")
    with pytest.raises(NotFoundError):
        chambers.get_sensor(conn, "NOPE")


def test_sensor_status_transitions(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    assert chambers.set_sensor_status(conn, "FZ-01-S1", status="faulty")["status"] == "faulty"
    assert chambers.set_sensor_status(conn, "FZ-01-S1", status="active")["status"] == "active"
    assert chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")["status"] == "retired"
    with pytest.raises(StateError, match="retired"):
        chambers.set_sensor_status(conn, "FZ-01-S1", status="active")


def test_retire_sensor_blocked_by_unresolved_excursion(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -10_000, T0)
    with pytest.raises(StateError, match="unresolved excursion"):
        chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")
    # Marking faulty stays possible: that is what a failing probe needs.
    assert chambers.set_sensor_status(conn, "FZ-01-S1", status="faulty")["status"] == "faulty"


def test_calibrate_sensor_schedules_next_due(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    calibrated = chambers.calibrate_sensor(
        conn, "FZ-01-S1", calibrated_at="2026-12-01T00:00:00Z", interval_days=90
    )
    assert calibrated["last_calibrated_at"] == "2026-12-01T00:00:00Z"
    assert calibrated["calibration_due_at"] == "2027-03-01T00:00:00Z"
    explicit = chambers.calibrate_sensor(
        conn,
        "FZ-01-S1",
        calibrated_at="2026-12-01T00:00:00Z",
        due_at="2027-06-01T00:00:00Z",
    )
    assert explicit["calibration_due_at"] == "2027-06-01T00:00:00Z"
    with pytest.raises(ValidationError, match="due date"):
        chambers.calibrate_sensor(
            conn,
            "FZ-01-S1",
            calibrated_at="2026-12-01T00:00:00Z",
            due_at="2026-11-01T00:00:00Z",
        )


def test_calibrate_sensor_without_stated_due_or_interval_refused(
    conn: sqlite3.Connection,
) -> None:
    make_chamber(conn)
    make_sensor(conn)
    before = chambers.get_sensor(conn, "FZ-01-S1")
    with pytest.raises(ValidationError, match="no default calibration interval"):
        chambers.calibrate_sensor(conn, "FZ-01-S1", calibrated_at="2026-12-01T00:00:00Z")
    after = chambers.get_sensor(conn, "FZ-01-S1")
    assert after["last_calibrated_at"] == before["last_calibrated_at"]
    assert after["calibration_due_at"] == before["calibration_due_at"]


def test_calibrate_retired_sensor_rejected(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")
    with pytest.raises(StateError, match="retired"):
        chambers.calibrate_sensor(conn, "FZ-01-S1", interval_days=90)


def test_calibration_due_report(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="S-OVERDUE", calibration_due_at="2026-12-10T00:00:00Z"
    )
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="S-SOON", calibration_due_at="2027-01-05T00:00:00Z"
    )
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="S-LATER", calibration_due_at="2027-06-01T00:00:00Z"
    )
    chambers.add_sensor(conn, chamber_code="FZ-01", code="S-UNKNOWN")
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="S-RETIRED", calibration_due_at="2026-12-01T00:00:00Z"
    )
    chambers.set_sensor_status(conn, "S-RETIRED", status="retired")
    due = chambers.calibration_due(conn, within_days=30, as_of="2026-12-20T00:00:00Z")
    assert [entry["code"] for entry in due] == ["S-UNKNOWN", "S-OVERDUE", "S-SOON"]
    by_code = {entry["code"]: entry for entry in due}
    assert by_code["S-UNKNOWN"]["never_calibrated"] is True
    assert by_code["S-OVERDUE"]["overdue"] is True
    assert by_code["S-OVERDUE"]["days_until_due"] == -10
    assert by_code["S-SOON"]["overdue"] is False
    assert by_code["S-SOON"]["days_until_due"] == 16
