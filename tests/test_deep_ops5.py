"""Deep boundary tests for mapping studies and calibration (round 13).

Pins the exact pass/fail edges of uniformity analysis (spread equal
to tolerance, placement means on the band edges, coverage one short),
the half-up mean rounding on negative temperatures, calibration
result derivation at the tolerance boundary, drift signs across
visits, and the overdue report's horizon edges.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator

import pytest

from frostline import chambers, mapping, mapping_reports
from frostline.errors import StateError, ValidationError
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


def make_study(conn: sqlite3.Connection, **overrides: object) -> str:
    kwargs: dict[str, object] = {
        "chamber_code": "FZ-01",
        "window_start": WINDOW[0],
        "window_end": WINDOW[1],
        "protocol": "loaded",
        "tolerance_milli": 2_000,
        "min_readings": 3,
    }
    kwargs.update(overrides)
    return str(mapping.create_study(conn, **kwargs)["number"])  # type: ignore[arg-type]


def rows(label: str, temps: list[int], *, start_hour: int = 0) -> list[dict[str, object]]:
    return [
        {
            "label": label,
            "recorded_at": f"2026-12-20T{start_hour + hour:02d}:00:00Z",
            "temp_milli": temp,
        }
        for hour, temp in enumerate(temps)
    ]


def running_study(
    conn: sqlite3.Connection,
    placements: dict[str, list[int]],
    **overrides: object,
) -> str:
    number = make_study(conn, **overrides)
    for label in placements:
        mapping.add_placement(conn, number, label=label, logger_code=f"LOG-{label}")
    mapping.start_study(conn, number)
    batch: list[dict[str, object]] = []
    for label, temps in placements.items():
        batch.extend(rows(label, temps))
    if batch:
        mapping.import_readings(conn, number, batch)
    return number


# -- uniformity pass/fail edges ---------------------------------------


def test_spread_exactly_at_tolerance_passes(mconn: sqlite3.Connection) -> None:
    number = running_study(
        mconn,
        {"P1": [-21_000] * 3, "P2": [-19_000] * 3},
        tolerance_milli=2_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["spread_milli"] == 2_000
    assert analysis["verdict"] == "pass"
    assert analysis["reasons"] == []


def test_spread_one_milli_over_tolerance_fails(mconn: sqlite3.Connection) -> None:
    number = running_study(
        mconn,
        {"P1": [-21_000] * 3, "P2": [-18_999] * 3},
        tolerance_milli=2_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["spread_milli"] == 2_001
    assert analysis["verdict"] == "fail"
    assert analysis["coverage_met"] is True
    assert len(analysis["reasons"]) == 1  # type: ignore[arg-type]
    assert "spread" in analysis["reasons"][0]  # type: ignore[index]


def test_zero_tolerance_needs_identical_means(mconn: sqlite3.Connection) -> None:
    same = running_study(mconn, {"P1": [-20_000] * 3, "P2": [-20_000] * 3}, tolerance_milli=0)
    assert mapping_reports.analyse_study(mconn, same)["verdict"] == "pass"
    off = running_study(mconn, {"P1": [-20_000] * 3, "P2": [-19_999] * 3}, tolerance_milli=0)
    assert mapping_reports.analyse_study(mconn, off)["verdict"] == "fail"


def test_placement_mean_on_band_edges_is_inside(mconn: sqlite3.Connection) -> None:
    number = running_study(
        mconn,
        {"LO": [-25_000] * 3, "HI": [-15_000] * 3},
        tolerance_milli=20_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["verdict"] == "pass"
    assert analysis["in_band_bp"] == 10_000
    assert analysis["hot_spot"] == "HI"
    assert analysis["cold_spot"] == "LO"


def test_placement_mean_one_milli_outside_band_fails(mconn: sqlite3.Connection) -> None:
    for temps in ([-25_001] * 3, [-14_999] * 3):
        number = running_study(mconn, {"P1": temps, "P2": [-20_000] * 3}, tolerance_milli=20_000)
        analysis = mapping_reports.analyse_study(mconn, number)
        assert analysis["verdict"] == "fail"
        assert any("outside the chamber band" in r for r in analysis["reasons"])  # type: ignore[union-attr]


def test_out_of_band_readings_do_not_fail_a_good_mean(mconn: sqlite3.Connection) -> None:
    # One wild reading is evidence in in_band_bp, not a verdict input:
    # the mean stays in band and the spread stays within tolerance.
    number = running_study(
        mconn,
        {"P1": [-20_000, -20_000, -5_000], "P2": [-20_000] * 3},
        tolerance_milli=6_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["verdict"] == "pass"
    assert analysis["in_band_bp"] == 5 * 10_000 // 6
    p1 = analysis["placements"][0]  # type: ignore[index]
    assert p1["in_band_bp"] == 2 * 10_000 // 3
    assert p1["max_milli"] == -5_000


def test_hot_and_cold_spot_with_zero_mean(mconn: sqlite3.Connection) -> None:
    # A chiller placement averaging exactly 0.000 C is the cold spot,
    # not a missing value.
    number = running_study(
        mconn,
        {"ZERO": [0, 0, 0], "WARM": [3_000, 3_000, 3_000]},
        chamber_code="CH-01",
        tolerance_milli=5_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["cold_spot"] == "ZERO"
    assert analysis["hot_spot"] == "WARM"
    assert analysis["spread_milli"] == 3_000
    assert analysis["verdict"] == "pass"


def test_single_placement_spread_is_zero(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn, {"ONLY": [-20_100, -19_900, -20_000]})
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["spread_milli"] == 0
    assert analysis["hot_spot"] == analysis["cold_spot"] == "ONLY"
    assert analysis["placements"][0]["deviation_milli"] == 0  # type: ignore[index]


def test_mean_rounds_half_up_once(mconn: sqlite3.Connection) -> None:
    # (-20001 + -20000) / 2 = -20000.5 -> half-up is -20000, and
    # (-20003 + -20000) / 2 = -20001.5 -> -20001 (toward +infinity).
    number = running_study(
        mconn,
        {"P1": [-20_001, -20_000], "P2": [-20_003, -20_000]},
        min_readings=2,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    means = {p["label"]: p["mean_milli"] for p in analysis["placements"]}  # type: ignore[union-attr]
    assert means == {"P1": -20_000, "P2": -20_001}
    # Room mean over all four readings: -80004 / 4 exactly.
    assert analysis["room_mean_milli"] == -20_001


def test_deviation_signs_around_room_mean(mconn: sqlite3.Connection) -> None:
    number = running_study(
        mconn,
        {"COLD": [-22_000] * 3, "MID": [-20_000] * 3, "HOT": [-18_000] * 3},
        tolerance_milli=5_000,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    deviations = {p["label"]: p["deviation_milli"] for p in analysis["placements"]}  # type: ignore[union-attr]
    assert deviations == {"COLD": -2_000, "MID": 0, "HOT": 2_000}
    assert analysis["room_mean_milli"] == -20_000


# -- coverage minimums -------------------------------------------------


def test_coverage_exactly_at_minimum_completes(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn, {"P1": [-20_000] * 3}, min_readings=3)
    assert mapping_reports.analyse_study(mconn, number)["coverage_met"] is True
    assert mapping.complete_study(mconn, number)["verdict"] == "pass"


def test_coverage_one_short_per_placement(mconn: sqlite3.Connection) -> None:
    number = running_study(
        mconn,
        {"P1": [-20_000] * 3, "P2": [-20_000] * 2},
        min_readings=3,
    )
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["coverage_met"] is False
    assert analysis["verdict"] == "fail"
    assert analysis["reasons"] == ["placement P2 has 2 of 3 required readings"]
    with pytest.raises(StateError, match="lacks reading coverage"):
        mapping.complete_study(mconn, number)
    # One more reading at a fresh timestamp closes the gap.
    mapping.import_readings(mconn, number, rows("P2", [-20_000], start_hour=5))
    assert mapping.complete_study(mconn, number)["verdict"] == "pass"


def test_placement_without_readings_has_no_stats(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn, {"P1": [-20_000] * 3, "P2": []}, min_readings=1)
    analysis = mapping_reports.analyse_study(mconn, number)
    p2 = analysis["placements"][1]  # type: ignore[index]
    assert p2["reading_count"] == 0
    assert p2["mean_milli"] is None
    assert p2["in_band_bp"] is None
    assert p2["deviation_milli"] is None
    # The empty placement does not drag the spread or the spots.
    assert analysis["spread_milli"] == 0
    assert analysis["hot_spot"] == "P1"
    assert analysis["coverage_met"] is False


def test_study_without_placements_analysis(mconn: sqlite3.Connection) -> None:
    number = make_study(mconn)
    analysis = mapping_reports.analyse_study(mconn, number)
    assert analysis["placement_count"] == 0
    assert analysis["reading_count"] == 0
    assert analysis["room_mean_milli"] is None
    assert analysis["spread_milli"] is None
    assert analysis["hot_spot"] is None
    assert analysis["in_band_bp"] is None
    assert analysis["coverage_met"] is False
    assert analysis["reasons"] == ["study has no placements"]


def test_min_readings_one_and_tolerance_caps(mconn: sqlite3.Connection) -> None:
    number = running_study(mconn, {"P1": [-20_000]}, min_readings=1, tolerance_milli=20_000)
    assert mapping.complete_study(mconn, number)["verdict"] == "pass"
    with pytest.raises(ValidationError):
        make_study(mconn, min_readings=0)
    with pytest.raises(ValidationError):
        make_study(mconn, tolerance_milli=20_001)
    with pytest.raises(ValidationError):
        make_study(mconn, tolerance_milli=-1)


def test_readings_at_window_edges_are_inside(mconn: sqlite3.Connection) -> None:
    number = make_study(mconn, min_readings=2)
    mapping.add_placement(mconn, number, label="P1", logger_code="LOG-1")
    mapping.start_study(mconn, number)
    result = mapping.import_readings(
        mconn,
        number,
        [
            {"label": "P1", "recorded_at": WINDOW[0], "temp_milli": -20_000},
            {"label": "P1", "recorded_at": WINDOW[1], "temp_milli": -20_000},
        ],
    )
    assert result["imported"] == 2
    with pytest.raises(ValidationError, match="outside the study window"):
        mapping.add_reading(
            mconn, number, label="P1", recorded_at="2026-12-22T00:00:01Z", temp_milli=-20_000
        )
    with pytest.raises(ValidationError, match="outside the study window"):
        mapping.add_reading(
            mconn, number, label="P1", recorded_at="2026-12-19T23:59:59Z", temp_milli=-20_000
        )


def test_uniformity_report_latest_completed_wins(mconn: sqlite3.Connection) -> None:
    first = running_study(mconn, {"P1": [-20_000] * 3, "P2": [-14_000] * 3}, tolerance_milli=1_000)
    mapping.complete_study(mconn, first)
    second = running_study(mconn, {"P1": [-20_000] * 3})
    mapping.complete_study(mconn, second)
    report = mapping_reports.uniformity_report(mconn)
    assert report["mapped_chambers"] == 1
    assert report["passing"] == 1
    assert report["failing"] == 0
    assert report["chambers"][0]["study_number"] == second  # type: ignore[index]
    # A chamber with only a running study is not mapped yet.
    running_study(mconn, {"P1": [2_000] * 3}, chamber_code="CH-01")
    report = mapping_reports.uniformity_report(mconn)
    assert report["mapped_chambers"] == 1
    filtered = mapping_reports.uniformity_report(mconn, chamber_code="ch-01")
    assert filtered["chambers"] == []


# -- calibration result edges and drift signs --------------------------


def calibrate(
    conn: sqlite3.Connection,
    ref: str,
    found: int,
    left: int,
    *,
    at: str = "2026-06-01T00:00:00Z",
    sensor: str = "FZ-01-A",
    **kwargs: object,
) -> dict[str, object]:
    return mapping.record_calibration(
        conn,
        sensor,
        certificate_ref=ref,
        as_found_milli=found,
        as_left_milli=left,
        calibrated_at=at,
        **kwargs,  # type: ignore[arg-type]
    )


def test_calibration_result_at_tolerance_boundary(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=180, tolerance_milli=500)
    # Exactly at tolerance on both sides is a pass, either sign.
    assert calibrate(mconn, "C1", 500, -500)["result"] == "pass"
    # One milli over as-found, brought back inside: adjusted.
    assert calibrate(mconn, "C2", 501, 500, at="2026-06-02T00:00:00Z")["result"] == "adjusted"
    assert calibrate(mconn, "C3", -501, -500, at="2026-06-03T00:00:00Z")["result"] == "adjusted"
    # One milli over as-left is a fail however good the arrival was.
    assert calibrate(mconn, "C4", 0, 501, at="2026-06-04T00:00:00Z")["result"] == "fail"
    assert chambers.get_sensor(mconn, "FZ-01-A")["status"] == "faulty"


def test_calibration_error_and_tolerance_caps(mconn: sqlite3.Connection) -> None:
    result = calibrate(mconn, "C1", 20_000, -20_000, tolerance_milli=20_000, interval_days=180)
    assert result["result"] == "pass"
    with pytest.raises(ValidationError):
        calibrate(mconn, "C2", 20_001, 0, tolerance_milli=500, interval_days=180)
    with pytest.raises(ValidationError):
        calibrate(mconn, "C3", 0, -20_001, tolerance_milli=500, interval_days=180)
    with pytest.raises(ValidationError):
        calibrate(mconn, "C4", 0, 0, tolerance_milli=20_001, interval_days=180)
    with pytest.raises(ValidationError):
        mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=0, tolerance_milli=500)
    with pytest.raises(ValidationError):
        mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=3651, tolerance_milli=500)


def test_drift_signs_across_visits(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=90, tolerance_milli=1_000)
    calibrate(mconn, "C1", 200, 100, at="2026-01-01T00:00:00Z")
    calibrate(mconn, "C2", -300, -100, at="2026-04-01T00:00:00Z")  # drift -400
    calibrate(mconn, "C3", 250, 0, at="2026-07-01T00:00:00Z")  # drift +350
    entry = mapping_reports.drift_report(mconn, sensor_code="FZ-01-A")["sensors"][0]  # type: ignore[index]
    assert entry["certificates"] == 3
    assert entry["latest_drift_milli"] == 350
    assert entry["max_abs_drift_milli"] == 400
    assert entry["latest_as_left_milli"] == 0
    assert entry["fails"] == 0
    assert entry["adjusted"] == 0


def test_drift_single_certificate_is_unknown(mconn: sqlite3.Connection) -> None:
    calibrate(mconn, "C1", 900, 100, tolerance_milli=500, interval_days=180)
    entry = mapping_reports.drift_report(mconn)["sensors"][0]  # type: ignore[index]
    assert entry["latest_drift_milli"] is None
    assert entry["max_abs_drift_milli"] is None
    assert entry["latest_result"] == "adjusted"
    empty = mapping_reports.drift_report(mconn, sensor_code="CH-01-A")
    assert empty == {"sensors": [], "sensor_count": 0}


def test_backdated_certificate_keeps_latest_summary(mconn: sqlite3.Connection) -> None:
    # Recording an older certificate late must not rewind the sensor
    # summary (or mark it faulty) behind the newest visit.
    calibrate(
        mconn, "NEW", 100, 50, at="2026-11-01T00:00:00Z", tolerance_milli=500, interval_days=180
    )
    calibrate(
        mconn,
        "OLD",
        2_000,
        1_500,
        at="2026-05-01T00:00:00Z",
        tolerance_milli=500,
        interval_days=180,
    )
    sensor = chambers.get_sensor(mconn, "FZ-01-A")
    assert sensor["last_calibrated_at"] == "2026-11-01T00:00:00Z"
    assert sensor["status"] == "active"
    entry = mapping_reports.drift_report(mconn, sensor_code="FZ-01-A")["sensors"][0]  # type: ignore[index]
    assert entry["latest_result"] == "pass"
    assert entry["fails"] == 1
    assert entry["latest_drift_milli"] == 100 - 1_500


def test_inactive_plan_supplies_no_values(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(
        mconn, "FZ-01-A", interval_days=30, tolerance_milli=100, active=False
    )
    # An inactive plan is not a source of values, and there is no
    # built-in tolerance or interval behind it.
    with pytest.raises(ValidationError, match="no active calibration plan"):
        calibrate(mconn, "C1", 400, 400, at="2026-06-01T00:00:00Z")
    assert mconn.execute("SELECT COUNT(*) FROM sensor_calibrations").fetchone()[0] == 0
    result = calibrate(
        mconn, "C1", 400, 400, at="2026-06-01T00:00:00Z", tolerance_milli=500, interval_days=180
    )
    assert result["result"] == "pass"
    assert result["tolerance_milli"] == 500
    assert result["due_at"] == "2026-11-28T00:00:00Z"


def test_certificate_overrides_beat_plan(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=30, tolerance_milli=100)
    result = calibrate(
        mconn, "C1", 400, 400, at="2026-06-01T00:00:00Z", tolerance_milli=500, interval_days=10
    )
    assert result["result"] == "pass"
    assert result["due_at"] == "2026-06-11T00:00:00Z"


# -- overdue report edges ----------------------------------------------


def test_overdue_horizon_and_due_today_edges(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=30, tolerance_milli=500)
    calibrate(mconn, "C1", 0, 0, at="2026-11-20T00:00:00Z")  # due 2026-12-20
    # Due exactly today: listed, not overdue.
    report = mapping_reports.calibration_overdue(mconn, within_days=0, as_of=WINDOW[0])
    by_code = {e["sensor_code"]: e for e in report["due"]}  # type: ignore[union-attr]
    assert by_code["FZ-01-A"]["overdue"] is False
    assert by_code["FZ-01-A"]["days_until_due"] == 0
    # One day earlier with a zero horizon: outside the window.
    report = mapping_reports.calibration_overdue(mconn, within_days=0, as_of="2026-12-19T00:00:00Z")
    assert "FZ-01-A" not in {e["sensor_code"] for e in report["due"]}  # type: ignore[union-attr]
    # Horizon edge is inclusive.
    report = mapping_reports.calibration_overdue(mconn, within_days=1, as_of="2026-12-19T00:00:00Z")
    assert "FZ-01-A" in {e["sensor_code"] for e in report["due"]}  # type: ignore[union-attr]
    # One second past the due moment counts overdue, same calendar day.
    report = mapping_reports.calibration_overdue(mconn, within_days=0, as_of="2026-12-20T00:00:01Z")
    entry = {e["sensor_code"]: e for e in report["due"]}["FZ-01-A"]  # type: ignore[union-attr]
    assert entry["overdue"] is True
    assert entry["days_until_due"] == 0


def test_overdue_never_calibrated_sorts_first(mconn: sqlite3.Connection) -> None:
    mapping.set_calibration_plan(mconn, "FZ-01-A", interval_days=30, tolerance_milli=500)
    calibrate(mconn, "C1", 0, 0, at="2026-10-01T00:00:00Z")  # long overdue
    report = mapping_reports.calibration_overdue(mconn, within_days=30, as_of=WINDOW[0])
    assert report["due"][0]["sensor_code"] == "CH-01-A"  # type: ignore[index]
    assert report["due"][0]["never_calibrated"] is True  # type: ignore[index]
    assert report["due"][1]["days_until_due"] == -50  # type: ignore[index]
    assert report["overdue_count"] == 2


def test_overdue_excludes_retired_and_validates_window(mconn: sqlite3.Connection) -> None:
    chambers.set_sensor_status(mconn, "CH-01-A", status="retired")
    report = mapping_reports.calibration_overdue(mconn, within_days=30, as_of=WINDOW[0])
    assert {e["sensor_code"] for e in report["due"]} == {"FZ-01-A"}  # type: ignore[union-attr]
    with pytest.raises(ValidationError):
        mapping_reports.calibration_overdue(mconn, within_days=-1)
    with pytest.raises(ValidationError):
        mapping_reports.calibration_overdue(mconn, within_days=True)  # type: ignore[arg-type]


# -- seeded invariant ---------------------------------------------------


def test_seeded_readings_reconcile_with_model(mconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    placements = {
        f"P{index}": [rng.randint(-24_000, -16_000) for _ in range(rng.randint(3, 9))]
        for index in range(6)
    }
    number = running_study(mconn, placements, tolerance_milli=20_000, min_readings=3)
    analysis = mapping_reports.analyse_study(mconn, number)
    all_temps = [temp for temps in placements.values() for temp in temps]
    assert analysis["reading_count"] == len(all_temps)
    expected_room = (2 * sum(all_temps) + len(all_temps)) // (2 * len(all_temps))
    assert analysis["room_mean_milli"] == expected_room
    means = {}
    for label, temps in placements.items():
        means[label] = (2 * sum(temps) + len(temps)) // (2 * len(temps))
    assert analysis["spread_milli"] == max(means.values()) - min(means.values())
    assert analysis["hot_spot"] == max(means, key=lambda label: means[label])
    assert analysis["cold_spot"] == min(means, key=lambda label: means[label])
    in_band = sum(1 for temp in all_temps if -25_000 <= temp <= -15_000)
    assert analysis["in_band_bp"] == in_band * 10_000 // len(all_temps)
    for entry in analysis["placements"]:  # type: ignore[union-attr]
        temps = placements[entry["label"]]
        assert entry["reading_count"] == len(temps)
        assert entry["mean_milli"] == means[entry["label"]]
        assert entry["min_milli"] == min(temps)
        assert entry["max_milli"] == max(temps)
        assert entry["deviation_milli"] == means[entry["label"]] - expected_room
