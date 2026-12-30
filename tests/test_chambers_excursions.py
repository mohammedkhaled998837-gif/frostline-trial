"""Service tests for temperature readings and excursions."""

from __future__ import annotations

import sqlite3

import pytest

from chambers_helpers import T0, make_chamber, make_sensor, read
from frostline import chambers, chambers_monitoring
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError

# ---------------------------------------------------------------------------
# Readings and excursions
# ---------------------------------------------------------------------------


def test_in_range_reading_opens_no_excursion(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    result = read(conn, -20_000, T0)
    assert result["in_range"] is True
    assert result["excursion_action"] == "none"
    assert result["excursion_id"] is None
    assert result["temp"] == "-20.0C"
    assert chambers_monitoring.list_excursions(conn) == []


@pytest.mark.parametrize(
    ("temp_milli", "severity"),
    [
        (-16_000, "minor"),  # exactly 2C above the -18C maximum
        (-15_999, "major"),
        (-13_000, "major"),  # exactly 5C above
        (-12_999, "critical"),
        (-27_000, "minor"),  # exactly 2C below the -25C minimum
        (-30_001, "critical"),
    ],
)
def test_excursion_severity_thresholds(
    conn: sqlite3.Connection, temp_milli: int, severity: str
) -> None:
    make_chamber(conn)
    make_sensor(conn)
    result = read(conn, temp_milli, T0)
    assert result["excursion_action"] == "opened"
    excursion = chambers_monitoring.get_excursion(conn, result["excursion_id"])
    assert excursion["severity"] == severity
    assert excursion["ongoing"] is True
    assert excursion["status"] == "open"


def test_excursion_extends_and_tracks_peak(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -16_000, T0)
    extended = read(conn, -14_000, "2026-12-20T00:30:00Z")
    assert extended["excursion_action"] == "extended"
    assert extended["excursion_id"] == opened["excursion_id"]
    read(conn, -15_000, "2026-12-20T01:00:00Z")
    excursion = chambers_monitoring.get_excursion(conn, opened["excursion_id"])
    assert excursion["peak_milli"] == -14_000
    assert excursion["peak_deviation_milli"] == 4_000
    assert excursion["severity"] == "major"
    assert len(chambers_monitoring.list_excursions(conn)) == 1


def test_sustained_excursion_escalates_severity(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -17_000, T0)  # 1C over: minor at first
    assert chambers_monitoring.get_excursion(conn, opened["excursion_id"])["severity"] == "minor"
    read(conn, -17_000, "2026-12-20T05:00:00Z")  # still out after five hours
    excursion = chambers_monitoring.get_excursion(conn, opened["excursion_id"])
    assert excursion["severity"] == "major"


def test_return_to_range_closes_but_does_not_resolve(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -14_000, T0)
    closed = read(conn, -20_000, "2026-12-20T02:00:00Z")
    assert closed["excursion_action"] == "closed"
    excursion = chambers_monitoring.get_excursion(conn, opened["excursion_id"])
    assert excursion["ended_at"] == "2026-12-20T02:00:00Z"
    assert excursion["duration_minutes"] == 120
    assert excursion["ongoing"] is False
    assert excursion["status"] == "open"  # awaiting a human, not auto-resolved


def test_below_band_excursion_direction(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -28_000, T0)
    excursion = chambers_monitoring.get_excursion(conn, opened["excursion_id"])
    assert excursion["direction"] == "below"
    assert excursion["peak_deviation_milli"] == 3_000


def test_jump_across_band_closes_old_and_opens_new(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    first = read(conn, -14_000, T0)
    second = read(conn, -28_000, "2026-12-20T01:00:00Z")
    assert second["excursion_action"] == "opened"
    assert second["excursion_id"] != first["excursion_id"]
    old = chambers_monitoring.get_excursion(conn, first["excursion_id"])
    assert old["ended_at"] == "2026-12-20T01:00:00Z"
    new = chambers_monitoring.get_excursion(conn, second["excursion_id"])
    assert new["direction"] == "below"
    assert new["ongoing"] is True


def test_new_breach_after_close_opens_fresh_excursion(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    first = read(conn, -14_000, T0)
    read(conn, -20_000, "2026-12-20T01:00:00Z")
    second = read(conn, -14_000, "2026-12-20T02:00:00Z")
    assert second["excursion_action"] == "opened"
    assert second["excursion_id"] != first["excursion_id"]
    unresolved = chambers_monitoring.list_excursions(conn, status="open")
    assert len(unresolved) == 2


def test_duplicate_reading_is_idempotent(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    first = read(conn, -14_000, T0)
    again = read(conn, -14_000, T0)
    assert again["duplicate"] is True
    assert again["excursion_action"] == "duplicate"
    assert again["id"] == first["id"]
    assert len(chambers_monitoring.list_readings(conn)) == 1
    assert len(chambers_monitoring.list_excursions(conn)) == 1


def test_conflicting_reading_same_timestamp_rejected(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -20_000, T0)
    with pytest.raises(ConflictError, match="conflicting"):
        read(conn, -19_000, T0)


def test_backdated_reading_is_history_only(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -14_000, "2026-12-20T02:00:00Z")
    backdated = read(conn, -20_000, T0)
    assert backdated["excursion_action"] == "historical"
    excursion = chambers_monitoring.get_excursion(conn, opened["excursion_id"])
    assert excursion["ongoing"] is True  # later evidence still stands
    assert len(chambers_monitoring.list_readings(conn)) == 2


def test_reading_rejected_for_faulty_and_retired_sensors(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    chambers.set_sensor_status(conn, "FZ-01-S1", status="faulty")
    with pytest.raises(StateError, match="faulty"):
        read(conn, -20_000, T0)
    chambers.set_sensor_status(conn, "FZ-01-S1", status="retired")
    with pytest.raises(StateError, match="retired"):
        read(conn, -20_000, T0)


def test_reading_accepted_during_maintenance(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    chambers.update_chamber(conn, "FZ-01", status="maintenance")
    result = read(conn, -10_000, T0)
    assert result["excursion_action"] == "opened"


def test_reading_validation(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    with pytest.raises(ValidationError, match="plausible"):
        read(conn, 500_000, T0)
    with pytest.raises(ValidationError, match="source"):
        chambers_monitoring.record_reading(
            conn, sensor_code="FZ-01-S1", temp_milli=-20_000, recorded_at=T0, source="guess"
        )
    with pytest.raises(ValidationError, match="timezone"):
        read(conn, -20_000, "2026-12-20T00:00:00")
    with pytest.raises(NotFoundError):
        read(conn, -20_000, T0, sensor="NOPE")


def test_list_readings_filters_and_order(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    make_sensor(conn, "FZ-01-S2")
    read(conn, -20_000, T0)
    read(conn, -14_000, "2026-12-20T01:00:00Z")
    read(conn, -21_000, "2026-12-20T02:00:00Z", sensor="FZ-01-S2")
    all_readings = chambers_monitoring.list_readings(conn)
    assert [r["recorded_at"] for r in all_readings] == [
        "2026-12-20T02:00:00Z",
        "2026-12-20T01:00:00Z",
        T0,
    ]
    breaches = chambers_monitoring.list_readings(conn, out_of_range_only=True)
    assert [r["temp_milli"] for r in breaches] == [-14_000]
    window = chambers_monitoring.list_readings(
        conn, sensor_code="FZ-01-S1", since="2026-12-20T00:30:00Z"
    )
    assert [r["temp_milli"] for r in window] == [-14_000]
    by_chamber = chambers_monitoring.list_readings(conn, chamber_code="FZ-01", limit=2)
    assert len(by_chamber) == 2


def test_temperature_history_statistics(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -20_000, T0)
    read(conn, -14_000, "2026-12-20T01:00:00Z")
    read(conn, -22_000, "2026-12-20T02:00:00Z")
    history = chambers_monitoring.temperature_history(conn, sensor_code="FZ-01-S1")
    assert history["reading_count"] == 3
    assert history["out_of_range_count"] == 1
    assert history["in_range_count"] == 2
    assert history["min_milli"] == -22_000
    assert history["max_milli"] == -14_000
    assert history["average_milli"] == -18_667
    assert history["first_recorded_at"] == T0
    assert history["last_recorded_at"] == "2026-12-20T02:00:00Z"
    chamber_history = chambers_monitoring.temperature_history(conn, chamber_code="FZ-01")
    assert chamber_history["scope"] == "chamber"
    assert chamber_history["reading_count"] == 3


def test_temperature_history_empty_and_bad_scope(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    history = chambers_monitoring.temperature_history(conn, sensor_code="FZ-01-S1")
    assert history["reading_count"] == 0
    assert history["min_milli"] is None
    assert history["average_temp"] is None
    with pytest.raises(ValidationError, match="exactly one"):
        chambers_monitoring.temperature_history(conn)
    with pytest.raises(ValidationError, match="exactly one"):
        chambers_monitoring.temperature_history(conn, sensor_code="FZ-01-S1", chamber_code="FZ-01")
    with pytest.raises(ValidationError, match="before since"):
        chambers_monitoring.temperature_history(
            conn,
            sensor_code="FZ-01-S1",
            since="2026-12-21T00:00:00Z",
            until="2026-12-20T00:00:00Z",
        )


# ---------------------------------------------------------------------------
# Excursion lifecycle and reporting
# ---------------------------------------------------------------------------


def open_and_close(conn: sqlite3.Connection) -> int:
    opened = read(conn, -14_000, T0)
    read(conn, -20_000, "2026-12-20T02:00:00Z")
    return int(opened["excursion_id"])


def test_excursion_acknowledge_and_resolve(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    excursion_id = open_and_close(conn)
    acked = chambers_monitoring.acknowledge_excursion(
        conn, excursion_id, actor="lee", note="checking the door seal"
    )
    assert acked["status"] == "acknowledged"
    assert acked["acknowledged_by"] == "lee"
    resolved = chambers_monitoring.resolve_excursion(
        conn, excursion_id, actor="lee", note="door left ajar during loading"
    )
    assert resolved["status"] == "resolved"
    assert resolved["resolved_by"] == "lee"
    assert resolved["resolution_note"] == "door left ajar during loading"


def test_excursion_lifecycle_guards(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    opened = read(conn, -14_000, T0)
    excursion_id = int(opened["excursion_id"])
    with pytest.raises(StateError, match="acknowledged before"):
        chambers_monitoring.resolve_excursion(conn, excursion_id, note="fixed")
    chambers_monitoring.acknowledge_excursion(conn, excursion_id, actor="lee")
    with pytest.raises(StateError, match="already acknowledged"):
        chambers_monitoring.acknowledge_excursion(conn, excursion_id, actor="lee")
    with pytest.raises(StateError, match="still ongoing"):
        chambers_monitoring.resolve_excursion(conn, excursion_id, note="fixed")
    read(conn, -20_000, "2026-12-20T01:00:00Z")
    with pytest.raises(ValidationError, match="resolution note"):
        chambers_monitoring.resolve_excursion(conn, excursion_id, note="  ")
    chambers_monitoring.resolve_excursion(conn, excursion_id, note="compressor restarted")
    with pytest.raises(StateError, match="already resolved"):
        chambers_monitoring.resolve_excursion(conn, excursion_id, note="again")
    with pytest.raises(StateError, match="already resolved"):
        chambers_monitoring.acknowledge_excursion(conn, excursion_id)
    with pytest.raises(NotFoundError):
        chambers_monitoring.get_excursion(conn, 999)


def test_list_excursions_filters(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    make_sensor(conn, "FZ-01-S2")
    read(conn, -14_000, T0)
    read(conn, -28_000, T0, sensor="FZ-01-S2")
    assert len(chambers_monitoring.list_excursions(conn, chamber_code="FZ-01")) == 2
    assert len(chambers_monitoring.list_excursions(conn, sensor_code="FZ-01-S2")) == 1
    assert len(chambers_monitoring.list_excursions(conn, severity="major")) == 2
    assert len(chambers_monitoring.list_excursions(conn, ongoing_only=True)) == 2
    assert chambers_monitoring.list_excursions(conn, status="resolved") == []


def test_excursion_report_aggregates(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    first = open_and_close(conn)
    chambers_monitoring.acknowledge_excursion(conn, first, actor="lee")
    chambers_monitoring.resolve_excursion(conn, first, actor="lee", note="door ajar")
    read(conn, -12_000, "2026-12-21T00:00:00Z")  # critical, still ongoing
    report = chambers_monitoring.excursion_report(conn)
    assert report["total"] == 2
    assert report["ongoing"] == 1
    assert report["by_severity"] == {"minor": 0, "major": 1, "critical": 1, "ungraded": 0}
    assert report["by_status"] == {"open": 1, "acknowledged": 0, "resolved": 1}
    assert report["by_direction"] == {"above": 2, "below": 0}
    assert report["affected_chambers"] == ["FZ-01"]
    assert report["total_duration_minutes"] == 120
    assert report["longest_duration_minutes"] == 120
    assert report["worst_peak_deviation_milli"] == 6_000
    filtered = chambers_monitoring.excursion_report(conn, status="resolved")
    assert filtered["total"] == 1


def test_reading_rejected_in_decommissioned_chamber(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    # Seeded directly: the service layer refuses to decommission a
    # chamber that still has an active sensor.
    with conn:
        conn.execute("UPDATE chambers SET status = 'decommissioned' WHERE code = 'FZ-01'")
    with pytest.raises(StateError, match="decommissioned"):
        read(conn, -20_000, T0)


def test_add_sensor_rejects_due_before_calibration(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    with pytest.raises(ValidationError, match="due date"):
        chambers.add_sensor(
            conn,
            chamber_code="FZ-01",
            code="FZ-01-S1",
            last_calibrated_at="2026-12-01T00:00:00Z",
            calibration_due_at="2026-11-01T00:00:00Z",
        )


def test_summary_ignores_faulty_sensor_for_in_range(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -10_000, T0)
    chambers.set_sensor_status(conn, "FZ-01-S1", status="faulty")
    summary = chambers.chamber_summary(conn, "FZ-01")
    assert summary["in_range"] is None
    assert summary["latest_readings"][0]["in_range"] is False


def test_list_readings_until_and_history_window(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    read(conn, -20_000, T0)
    read(conn, -14_000, "2026-12-20T01:00:00Z")
    early = chambers_monitoring.list_readings(conn, until="2026-12-20T00:30:00Z")
    assert [r["temp_milli"] for r in early] == [-20_000]
    history = chambers_monitoring.temperature_history(
        conn,
        sensor_code="FZ-01-S1",
        since="2026-12-20T00:30:00Z",
        until="2026-12-20T02:00:00Z",
    )
    assert history["reading_count"] == 1
    assert history["max_milli"] == -14_000


def test_excursion_report_filters_and_bad_window(conn: sqlite3.Connection) -> None:
    make_chamber(conn)
    make_sensor(conn)
    open_and_close(conn)
    by_chamber = chambers_monitoring.excursion_report(conn, chamber_code="fz-01")
    assert by_chamber["total"] == 1
    assert by_chamber["chamber_code"] == "FZ-01"
    windowed = chambers_monitoring.excursion_report(
        conn, since="2026-12-19T00:00:00Z", until="2026-12-21T00:00:00Z"
    )
    assert windowed["total"] == 1
    outside = chambers_monitoring.excursion_report(conn, since="2026-12-25T00:00:00Z")
    assert outside["total"] == 0
    assert outside["longest_duration_minutes"] is None
    with pytest.raises(ValidationError, match="before since"):
        chambers_monitoring.excursion_report(
            conn, since="2026-12-21T00:00:00Z", until="2026-12-20T00:00:00Z"
        )
    with pytest.raises(ValidationError, match="status"):
        chambers_monitoring.excursion_report(conn, status="pending")
