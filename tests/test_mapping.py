"""Service tests for mapping studies and the calibration programme."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chambers, mapping, mapping_reports
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.mapping_schema import apply_mapping_schema

WINDOW = ("2026-12-20T00:00:00Z", "2026-12-22T00:00:00Z")


@pytest.fixture()
def mconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_mapping_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-15_000,
        target_milli=-20_000,
    )
    chambers.create_chamber(
        conn,
        code="CH-01",
        name="Chiller one",
        kind="chiller",
        temp_min_milli=0,
        temp_max_milli=5_000,
        target_milli=2_000,
    )
    chambers.add_sensor(conn, chamber_code="FZ-01", code="FZ-01-A")
    chambers.add_sensor(conn, chamber_code="CH-01", code="CH-01-A")
    yield conn


def make_study(conn: sqlite3.Connection, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "chamber_code": "FZ-01",
        "window_start": WINDOW[0],
        "window_end": WINDOW[1],
        "protocol": "loaded, doors cycled hourly",
        "tolerance_milli": 2_000,
        "min_readings": 3,
    }
    kwargs.update(overrides)
    return mapping.create_study(conn, **kwargs)  # type: ignore[arg-type]


def readings(label: str, temps: list[int]) -> list[dict[str, object]]:
    return [
        {
            "label": label,
            "recorded_at": f"2026-12-20T{hour:02d}:00:00Z",
            "temp_milli": temp,
        }
        for hour, temp in enumerate(temps)
    ]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in (
        "mapping_readings",
        "mapping_placements",
        "mapping_studies",
        "sensor_calibrations",
        "sensor_calibration_plans",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError):
        mapping.list_studies(conn)
    apply_mapping_schema(conn)
    apply_mapping_schema(conn)  # idempotent
    assert mapping.list_studies(conn) == []
    conn.execute("DROP TABLE mapping_readings")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_mapping_schema(conn)


def test_study_lifecycle_and_passing_verdict(mconn: sqlite3.Connection) -> None:
    study = make_study(mconn)
    number = str(study["number"])
    assert number.startswith("MAP-")
    assert study["status"] == "draft"
    with pytest.raises(StateError, match="no placements"):
        mapping.start_study(mconn, number)
    mapping.add_placement(mconn, number, label="P1", sensor_code="FZ-01-A", zone="core")
    mapping.add_placement(mconn, number, label="P2", logger_code="LOG-01", zone="door")
    with pytest.raises(ConflictError):
        mapping.add_placement(mconn, number, label="P1")
    with pytest.raises(ValidationError, match="not FZ-01"):
        mapping.add_placement(mconn, number, label="P3", sensor_code="CH-01-A")
    mapping.start_study(mconn, number)
    result = mapping.import_readings(
        mconn,
        number,
        readings("P1", [-20_000, -20_500, -19_500]) + readings("P2", [-18_500, -19_000, -18_000]),
    )
    assert result == {"study_number": number, "imported": 6, "duplicates": 0}
    again = mapping.import_readings(mconn, number, readings("P1", [-20_000]))
    assert again["duplicates"] == 1
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["coverage_met"] is True
    assert analysis["verdict"] == "pass"
    assert analysis["hot_spot"] == "P2"
    assert analysis["cold_spot"] == "P1"
    assert analysis["spread_milli"] == 1_500
    assert analysis["in_band_bp"] == 10_000
    completed = mapping.complete_study(mconn, number)
    assert completed["status"] == "completed"
    assert completed["verdict"] == "pass"
    with pytest.raises(StateError, match="placements are closed"):
        mapping.add_placement(mconn, number, label="P9")
    report = mapping_reports.uniformity_report(mconn)
    assert report["passing"] == 1
    assert report["chambers"][0]["chamber_code"] == "FZ-01"  # type: ignore[index]


def test_failing_verdict_spread_and_band(mconn: sqlite3.Connection) -> None:
    study = make_study(mconn, tolerance_milli=1_000)
    number = str(study["number"])
    mapping.add_placement(mconn, number, label="P1", logger_code="LOG-01")
    mapping.add_placement(mconn, number, label="P2", logger_code="LOG-02")
    mapping.start_study(mconn, number)
    mapping.import_readings(
        mconn,
        number,
        readings("P1", [-20_000, -20_000, -20_000]) + readings("P2", [-14_000, -14_500, -13_500]),
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["verdict"] == "fail"
    assert any("spread" in reason for reason in analysis["reasons"])  # type: ignore[union-attr]
    assert any("outside the chamber band" in r for r in analysis["reasons"])  # type: ignore[union-attr]
    completed = mapping.complete_study(mconn, number)
    assert completed["verdict"] == "fail"


def test_completion_refuses_missing_coverage(mconn: sqlite3.Connection) -> None:
    study = make_study(mconn, min_readings=5)
    number = str(study["number"])
    mapping.add_placement(mconn, number, label="P1", logger_code="LOG-01")
    mapping.start_study(mconn, number)
    mapping.import_readings(mconn, number, readings("P1", [-20_000, -20_100]))
    with pytest.raises(StateError, match="lacks reading coverage"):
        mapping.complete_study(mconn, number)
    assert mapping.get_study(mconn, number)["status"] == "running"


def test_import_validation_is_atomic(mconn: sqlite3.Connection) -> None:
    study = make_study(mconn)
    number = str(study["number"])
    mapping.add_placement(mconn, number, label="P1", logger_code="LOG-01")
    with pytest.raises(StateError, match="readings import while running"):
        mapping.import_readings(mconn, number, readings("P1", [-20_000]))
    mapping.start_study(mconn, number)
    with pytest.raises(ValidationError, match="outside the study window"):
        mapping.import_readings(
            mconn,
            number,
            [
                *readings("P1", [-20_000]),
                {"label": "P1", "recorded_at": "2026-12-25T00:00:00Z", "temp_milli": -20_000},
            ],
        )
    assert mapping.list_placements(mconn, number)[0]["reading_count"] == 0
    with pytest.raises(NotFoundError):
        mapping.import_readings(mconn, number, readings("PX", [-20_000]))
    with pytest.raises(ValidationError, match="no reading rows"):
        mapping.import_readings(mconn, number, [])
    mapping.add_reading(
        mconn, number, label="P1", recorded_at="2026-12-20T00:00:00Z", temp_milli=-20_000
    )
    with pytest.raises(ConflictError):
        mapping.add_reading(
            mconn, number, label="P1", recorded_at="2026-12-20T00:00:00Z", temp_milli=-20_000
        )


def test_study_validation_and_cancel(mconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="window end"):
        make_study(mconn, window_end=WINDOW[0])
    with pytest.raises(NotFoundError):
        make_study(mconn, chamber_code="NOPE")
    study = make_study(mconn)
    cancelled = mapping.cancel_study(mconn, str(study["number"]))
    assert cancelled["status"] == "cancelled"
    with pytest.raises(StateError, match="only a draft can start"):
        mapping.start_study(mconn, str(study["number"]))


def test_calibration_plan_certificate_and_drift(mconn: sqlite3.Connection) -> None:
    plan = mapping.set_calibration_plan(
        mconn, "FZ-01-A", interval_days=180, tolerance_milli=500, provider="CalLab"
    )
    assert plan["active"] is True
    first = mapping.record_calibration(
        mconn,
        "FZ-01-A",
        certificate_ref="CERT-1",
        as_found_milli=300,
        as_left_milli=100,
        calibrated_at="2026-06-01T00:00:00Z",
    )
    assert first["result"] == "pass"
    assert first["due_at"] == "2026-11-28T00:00:00Z"
    sensor = chambers.get_sensor(mconn, "FZ-01-A")
    assert sensor["last_calibrated_at"] == "2026-06-01T00:00:00Z"
    assert sensor["calibration_due_at"] == "2026-11-28T00:00:00Z"
    second = mapping.record_calibration(
        mconn,
        "FZ-01-A",
        certificate_ref="CERT-2",
        as_found_milli=900,
        as_left_milli=-100,
        calibrated_at="2026-11-20T00:00:00Z",
    )
    assert second["result"] == "adjusted"
    with pytest.raises(ConflictError):
        mapping.record_calibration(
            mconn,
            "FZ-01-A",
            certificate_ref="CERT-2",
            as_found_milli=0,
            as_left_milli=0,
            calibrated_at="2026-11-21T00:00:00Z",
        )
    drift = mapping_reports.drift_report(mconn, sensor_code="FZ-01-A")
    entry = drift["sensors"][0]  # type: ignore[index]
    assert entry["latest_drift_milli"] == 800  # 900 found - 100 left
    assert entry["max_abs_drift_milli"] == 800
    assert entry["adjusted"] == 1


def test_calibration_without_plan_or_stated_values_refused(
    mconn: sqlite3.Connection,
) -> None:
    # No plan is stored for this sensor, so tolerance and interval
    # have no source until the operator states them.
    with pytest.raises(ValidationError, match="no active calibration plan"):
        mapping.record_calibration(
            mconn,
            "FZ-01-A",
            certificate_ref="CERT-NONE",
            as_found_milli=0,
            as_left_milli=0,
            calibrated_at="2026-12-01T00:00:00Z",
        )
    with pytest.raises(ValidationError, match="no default interval"):
        mapping.record_calibration(
            mconn,
            "FZ-01-A",
            certificate_ref="CERT-NONE",
            as_found_milli=0,
            as_left_milli=0,
            calibrated_at="2026-12-01T00:00:00Z",
            tolerance_milli=500,
        )
    assert mconn.execute("SELECT COUNT(*) FROM sensor_calibrations").fetchone()[0] == 0
    with pytest.raises(TypeError, match="interval_days"):
        mapping.set_calibration_plan(mconn, "FZ-01-A", tolerance_milli=500)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="tolerance_milli"):
        mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=90)  # type: ignore[call-arg]
    assert mconn.execute("SELECT COUNT(*) FROM sensor_calibration_plans").fetchone()[0] == 0


def test_failed_calibration_marks_sensor_faulty(mconn: sqlite3.Connection) -> None:
    result = mapping.record_calibration(
        mconn,
        "CH-01-A",
        certificate_ref="CERT-X",
        as_found_milli=2_000,
        as_left_milli=1_500,
        calibrated_at="2026-12-01T00:00:00Z",
        tolerance_milli=500,
        interval_days=180,
    )
    assert result["result"] == "fail"
    assert chambers.get_sensor(mconn, "CH-01-A")["status"] == "faulty"
    chambers.set_sensor_status(mconn, "CH-01-A", status="retired")
    with pytest.raises(StateError, match="retired"):
        mapping.record_calibration(
            mconn,
            "CH-01-A",
            certificate_ref="CERT-Y",
            as_found_milli=0,
            as_left_milli=0,
            tolerance_milli=500,
            interval_days=180,
        )
    with pytest.raises(StateError, match="retired"):
        mapping.set_calibration_plan(mconn, "CH-01-A", interval_days=180, tolerance_milli=500)


def test_calibration_overdue_report(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(
        mconn, "FZ-01-A", interval_days=90, tolerance_milli=500, provider="CalLab"
    )
    mapping.record_calibration(
        mconn,
        "FZ-01-A",
        certificate_ref="CERT-1",
        as_found_milli=0,
        as_left_milli=0,
        calibrated_at="2026-09-01T00:00:00Z",
    )
    report = mapping_reports.calibration_overdue(
        mconn, within_days=30, as_of="2026-12-20T00:00:00Z"
    )
    by_code = {entry["sensor_code"]: entry for entry in report["due"]}  # type: ignore[union-attr]
    assert by_code["FZ-01-A"]["overdue"] is True
    assert by_code["FZ-01-A"]["days_until_due"] == -20
    assert by_code["FZ-01-A"]["provider"] == "CalLab"
    assert by_code["CH-01-A"]["never_calibrated"] is True
    assert report["overdue_count"] == 2
    assert report["never_calibrated_count"] == 1
