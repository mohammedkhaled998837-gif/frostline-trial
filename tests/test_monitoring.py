"""Tests for temperature analytics: sensor health, compliance, MKT,
excursion analytics, escalations, and alert rules.

Readings and excursions are seeded with direct SQL in crafted series
so each detector is proven against a known signal, not against the
recording path that round one already tests.
"""

from __future__ import annotations

import inspect
import sqlite3
from datetime import datetime, timedelta

import pytest

from frostline import (
    monitoring,
    monitoring_alerts,
    monitoring_compliance,
    monitoring_excursions,
)
from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import format_ts, parse_ts

BASE = parse_ts("2026-12-21T00:00:00Z")  # a Monday

# This scenario site's stated sensor-health policy. The detectors have
# no defaults, so every call below passes this policy in full (or a
# copy with one value changed) instead of relying on invented values:
# stuck is 6 identical readings spanning an hour, drift is 1.5C from
# the peer median over at least 4 readings, silence is 2 hours, and
# noise is judged over at least 6 readings at 2C stddev or a 5C jump.
HEALTH_POLICY = {
    "stuck_min_readings": 6,
    "stuck_min_minutes": 60,
    "drift_threshold_milli": 1_500,
    "drift_min_readings": 4,
    "silent_minutes": 120,
    "noisy_min_readings": 6,
    "noisy_stddev_milli": 2_000,
    "jump_threshold_milli": 5_000,
}


def ts(minutes: int) -> str:
    return format_ts(BASE + timedelta(minutes=minutes))


def seed_chamber(
    conn: sqlite3.Connection,
    code: str = "FZ-01",
    *,
    kind: str = "freezer",
    band_min: int = -25_000,
    band_max: int = -18_000,
    status: str = "active",
) -> int:
    cursor = conn.execute(
        "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
        "target_milli, severity_minor_limit_milli, severity_major_limit_milli, "
        "severity_sustained_minutes, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 2000, 5000, 240, ?, ?)",
        (code, code, kind, band_min, band_max, (band_min + band_max) // 2, status, ts(0)),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_sensor(
    conn: sqlite3.Connection, chamber_id: int, code: str, *, status: str = "active"
) -> int:
    cursor = conn.execute(
        "INSERT INTO sensors (chamber_id, code, status, created_at) VALUES (?, ?, ?, ?)",
        (chamber_id, code, status, ts(0)),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def seed_readings(
    conn: sqlite3.Connection,
    sensor_id: int,
    points: list[tuple[int, int]],
) -> None:
    """Insert (minutes-from-base, temp_milli) readings."""
    conn.executemany(
        "INSERT INTO readings (sensor_id, recorded_at, temp_milli, source) "
        "VALUES (?, ?, ?, 'probe')",
        [(sensor_id, ts(minutes), temp) for minutes, temp in points],
    )
    conn.commit()


def seed_excursion(
    conn: sqlite3.Connection,
    chamber_id: int,
    sensor_id: int,
    *,
    started: int,
    ended: int | None = None,
    peak: int = -15_000,
    direction: str = "above",
    severity: str = "major",
    status: str = "resolved",
    acknowledged: int | None = None,
    acknowledged_by: str = "",
) -> int:
    cursor = conn.execute(
        "INSERT INTO excursions (chamber_id, sensor_id, started_at, ended_at, peak_milli, "
        "direction, severity, status, acknowledged_by, acknowledged_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            chamber_id,
            sensor_id,
            ts(started),
            ts(ended) if ended is not None else "",
            peak,
            direction,
            severity,
            status,
            acknowledged_by,
            ts(acknowledged) if acknowledged is not None else "",
        ),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def findings_by_check(report: dict, check: str) -> list[dict]:
    return [item for item in report["findings"] if item["check"] == check]


# ---------------------------------------------------------------------------
# Mean kinetic temperature
# ---------------------------------------------------------------------------


def test_mkt_constant_series_equals_that_temperature() -> None:
    assert monitoring.mean_kinetic_temperature_milli([-21_000] * 12) == -21_000
    assert monitoring.mean_kinetic_temperature_milli([5_000]) == 5_000


def test_mkt_weights_warm_spike_above_arithmetic_mean() -> None:
    temps = [-20_000] * 9 + [-5_000]
    mkt = monitoring.mean_kinetic_temperature_milli(temps)
    mean = sum(temps) / len(temps)
    assert mkt > mean
    assert mkt < -5_000


def test_mkt_known_two_point_value() -> None:
    # Independent hand calculation with dH=83.144 kJ/mol, R=8.314462618:
    # T = 253.15K and 263.15K gives MKT of about 259.9K (-13.2C),
    # well above the -15C arithmetic mean.
    mkt = monitoring.mean_kinetic_temperature_milli([-20_000, -10_000])
    assert -13_600 < mkt < -12_800


def test_mkt_validation() -> None:
    with pytest.raises(ValidationError, match="at least one"):
        monitoring.mean_kinetic_temperature_milli([])
    with pytest.raises(ValidationError, match="activation energy"):
        monitoring.mean_kinetic_temperature_milli([-20_000], activation_energy_kj_per_mol=0)
    with pytest.raises(ValidationError, match="absolute zero"):
        monitoring.mean_kinetic_temperature_milli([-300_000])


def test_deviation_severity_matches_excursion_grading() -> None:
    limits = {"minor_limit_milli": 2_000, "major_limit_milli": 5_000}
    assert monitoring.deviation_severity(2_000, **limits) == "minor"
    assert monitoring.deviation_severity(2_001, **limits) == "major"
    assert monitoring.deviation_severity(5_000, **limits) == "major"
    assert monitoring.deviation_severity(5_001, **limits) == "critical"
    with pytest.raises(ValidationError, match="severity"):
        monitoring.severity_rank("severe")


def test_resolve_window_defaults_and_rejects_reversed() -> None:
    start, end = monitoring.resolve_window(at=ts(600), default_hours=2)
    assert (format_ts(start), format_ts(end)) == (ts(480), ts(600))
    with pytest.raises(ValidationError, match="before window end"):
        monitoring.resolve_window(since=ts(600), until=ts(600))


# ---------------------------------------------------------------------------
# Sensor health detectors
# ---------------------------------------------------------------------------


def test_stuck_sensor_detected_with_evidence(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    stuck = seed_sensor(conn, chamber, "FZ-01-S1")
    healthy = seed_sensor(conn, chamber, "FZ-01-S2")
    seed_readings(conn, stuck, [(index * 15, -21_000) for index in range(8)])
    seed_readings(conn, healthy, [(index * 15, -21_000 + (index % 3) * 100) for index in range(8)])
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(120), **HEALTH_POLICY)
    assert report["thresholds"] == HEALTH_POLICY
    stuck_findings = findings_by_check(report, "stuck")
    assert [item["sensor_code"] for item in stuck_findings] == ["FZ-01-S1"]
    evidence = stuck_findings[0]["evidence"]
    assert evidence["run_readings"] == 8
    assert evidence["run_minutes"] == 105
    assert evidence["temp"] == "-21.0C"
    assert report["sensors_checked"] == 2
    assert report["sensors_flagged"] == 1


def test_stuck_needs_both_count_and_span(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    # Eight identical readings but squeezed into 35 minutes.
    seed_readings(conn, sensor, [(index * 5, -21_000) for index in range(8)])
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(60), **HEALTH_POLICY)
    assert findings_by_check(report, "stuck") == []


def test_silent_and_never_reported_sensors(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    quiet = seed_sensor(conn, chamber, "FZ-01-S1")
    seed_sensor(conn, chamber, "FZ-01-S2")
    retired = seed_sensor(conn, chamber, "FZ-01-S3", status="retired")
    seed_readings(conn, quiet, [(0, -21_000), (30, -20_900)])
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(600), **HEALTH_POLICY)
    silent = {item["sensor_code"]: item for item in findings_by_check(report, "silent")}
    assert set(silent) == {"FZ-01-S1", "FZ-01-S2"}
    assert silent["FZ-01-S1"]["evidence"]["silent_minutes"] == 570
    assert silent["FZ-01-S1"]["severity"] == "critical"  # beyond 4x threshold
    assert silent["FZ-01-S2"]["evidence"]["last_reading_at"] is None
    assert report["sensors_checked"] == 2  # retired excluded
    assert retired  # seeded only to prove exclusion


def test_noisy_sensor_jumps_and_stddev(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    noisy = seed_sensor(conn, chamber, "FZ-01-S1")
    calm = seed_sensor(conn, chamber, "FZ-01-S2")
    seed_readings(
        conn, noisy, [(index * 10, -25_000 if index % 2 == 0 else -14_000) for index in range(8)]
    )
    seed_readings(conn, calm, [(index * 10, -21_000 + index * 10) for index in range(8)])
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(90), **HEALTH_POLICY)
    noisy_findings = findings_by_check(report, "noisy")
    assert [item["sensor_code"] for item in noisy_findings] == ["FZ-01-S1"]
    evidence = noisy_findings[0]["evidence"]
    assert evidence["jump_count"] == 7
    assert evidence["max_jump_milli"] == 11_000
    assert evidence["stddev_milli"] >= 2_000


def test_drift_against_peer_median(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensors = [seed_sensor(conn, chamber, f"FZ-01-S{index}") for index in (1, 2, 3)]
    # Two sensors agree near -21C; the third sits 3C warm, all varying
    # slightly so the stuck detector stays out of the way.
    for sensor, base_temp in zip(sensors, (-21_000, -21_100, -18_000), strict=True):
        seed_readings(
            conn, sensor, [(index * 15, base_temp + (index % 2) * 50) for index in range(6)]
        )
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(90), **HEALTH_POLICY)
    drift = findings_by_check(report, "drift")
    assert [item["sensor_code"] for item in drift] == ["FZ-01-S3"]
    assert drift[0]["evidence"]["offset_milli"] == pytest.approx(3_050, abs=60)
    assert drift[0]["evidence"]["peer_count"] == 2


def test_drift_not_judged_with_single_peer(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    first = seed_sensor(conn, chamber, "FZ-01-S1")
    second = seed_sensor(conn, chamber, "FZ-01-S2")
    seed_readings(conn, first, [(index * 15, -21_000 + index * 10) for index in range(6)])
    seed_readings(conn, second, [(index * 15, -15_000 + index * 10) for index in range(6)])
    report = monitoring.sensor_health(conn, since=ts(0), until=ts(90), **HEALTH_POLICY)
    assert findings_by_check(report, "drift") == []


def test_sensor_health_chamber_filter_and_validation(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    seed_sensor(conn, chamber, "FZ-01-S1")
    other = seed_chamber(conn, "CH-01", kind="chiller", band_min=0, band_max=5_000)
    seed_sensor(conn, other, "CH-01-S1")
    report = monitoring.sensor_health(
        conn, chamber_code="fz-01", since=ts(0), until=ts(60), **HEALTH_POLICY
    )
    assert report["chamber_code"] == "FZ-01"
    assert report["sensors_checked"] == 1
    with pytest.raises(NotFoundError):
        monitoring.sensor_health(
            conn, chamber_code="NOPE", since=ts(0), until=ts(60), **HEALTH_POLICY
        )
    with pytest.raises(ValidationError, match="silent threshold"):
        monitoring.sensor_health(
            conn, since=ts(0), until=ts(60), **{**HEALTH_POLICY, "silent_minutes": 0}
        )


# ---------------------------------------------------------------------------
# Chamber compliance
# ---------------------------------------------------------------------------


def test_compliance_time_in_band_lvcf(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    # Hourly readings over a 4h window: in, in, out (-15C), in.
    seed_readings(conn, sensor, [(0, -21_000), (60, -20_000), (120, -15_000), (180, -21_000)])
    # Site policy for this scenario: an hourly reading may be carried
    # forward for 60 minutes, stated explicitly at every call.
    report = monitoring_compliance.chamber_compliance(
        conn, since=ts(0), until=ts(240), max_gap_minutes=60
    )
    assert report["max_gap_minutes"] == 60
    row = report["chambers"][0]
    assert row["in_band_percent"] == 75.0
    assert row["coverage_percent"] == 100.0
    assert row["known_minutes"] == 240
    assert row["reading_count"] == 4
    assert row["mkt_milli"] > row["mean_milli"]  # warm hour weighs more
    assert row["max_milli"] == -15_000


def test_compliance_gap_cap_reports_unknown_not_compliant(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    seed_readings(conn, sensor, [(0, -21_000)])
    report = monitoring_compliance.chamber_compliance(
        conn, since=ts(0), until=ts(240), max_gap_minutes=60
    )
    row = report["chambers"][0]
    assert row["in_band_percent"] == 100.0
    assert row["coverage_percent"] == 25.0
    assert row["unknown_minutes"] == 180


def test_compliance_no_readings_and_excursion_overlap(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    seed_chamber(conn, "FZ-02")
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=30,
        ended=150,
        severity="critical",
        peak=-10_000,
        status="resolved",
    )
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=200,
        ended=None,
        severity="minor",
        peak=-17_000,
        status="open",
    )
    report = monitoring_compliance.chamber_compliance(
        conn, since=ts(0), until=ts(240), max_gap_minutes=60
    )
    rows = {row["chamber_code"]: row for row in report["chambers"]}
    assert rows["FZ-02"]["in_band_percent"] is None
    assert rows["FZ-02"]["mkt_milli"] is None
    first = rows["FZ-01"]
    assert first["excursion_count"] == 2
    assert first["excursions_by_severity"] == {
        "minor": 1,
        "major": 0,
        "critical": 1,
        "ungraded": 0,
    }
    # 120 finished minutes + ongoing clipped at window end (40).
    assert first["excursion_minutes_in_window"] == 160
    assert first["worst_deviation_milli"] == 8_000


def test_compliance_skips_decommissioned_unless_named(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    seed_chamber(conn, "FZ-OLD", status="decommissioned")
    report = monitoring_compliance.chamber_compliance(
        conn, since=ts(0), until=ts(60), max_gap_minutes=60
    )
    assert [row["chamber_code"] for row in report["chambers"]] == ["FZ-01"]
    named = monitoring_compliance.chamber_compliance(
        conn, chamber_code="FZ-OLD", since=ts(0), until=ts(60), max_gap_minutes=60
    )
    assert [row["chamber_code"] for row in named["chambers"]] == ["FZ-OLD"]
    with pytest.raises(ValidationError, match="max gap"):
        monitoring_compliance.chamber_compliance(conn, since=ts(0), until=ts(60), max_gap_minutes=0)


def test_sensor_health_thresholds_have_no_defaults() -> None:
    # Every threshold is site policy: required, keyword-only, and with
    # no default for an omitted value to fall back to.
    parameters = inspect.signature(monitoring.sensor_health).parameters
    for name in HEALTH_POLICY:
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is inspect.Parameter.empty


def test_carry_forward_cap_has_no_default() -> None:
    parameters = inspect.signature(monitoring_compliance.chamber_compliance).parameters
    assert parameters["max_gap_minutes"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["max_gap_minutes"].default is inspect.Parameter.empty
    # The MKT activation energy is a sourced physical constant, so its
    # documented default stays; only the invented policy value went.
    assert parameters["activation_energy_kj_per_mol"].default is not inspect.Parameter.empty


# ---------------------------------------------------------------------------
# Excursion analytics
# ---------------------------------------------------------------------------


def test_excursion_analytics_distribution_and_offenders(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    other_chamber = seed_chamber(conn, "FZ-02")
    other_sensor = seed_sensor(conn, other_chamber, "FZ-02-S1")
    # Monday 03:00, 10 minutes, acked after 5.
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=180,
        ended=190,
        severity="minor",
        peak=-17_000,
        acknowledged=185,
    )
    # Monday 03:30, 90 minutes, acked after 30.
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=210,
        ended=300,
        severity="major",
        peak=-14_000,
        acknowledged=240,
    )
    # Tuesday 03:15, still ongoing at window end, never acknowledged.
    seed_excursion(
        conn,
        other_chamber,
        other_sensor,
        started=1440 + 195,
        ended=None,
        severity="critical",
        peak=-8_000,
        status="open",
    )
    report = monitoring_excursions.excursion_analytics(conn, since=ts(0), until=ts(2880))
    assert report["total"] == 3
    assert report["ongoing"] == 1
    assert report["by_severity"] == {"minor": 1, "major": 1, "critical": 1, "ungraded": 0}
    assert report["duration_buckets"]["under_15m"] == 1
    assert report["duration_buckets"]["1h_to_4h"] == 1
    assert report["time_to_acknowledge"]["count"] == 2
    assert report["time_to_acknowledge"]["max_minutes"] == 30
    assert report["unacknowledged"] == 1
    assert report["time_to_return_to_range"]["count"] == 2
    assert report["repeat_chambers"][0]["code"] == "FZ-01"
    assert report["repeat_chambers"][0]["excursion_count"] == 2
    assert report["repeat_sensors"][0]["code"] == "FZ-01-S1"
    assert report["by_hour_utc"]["03"] == 3
    assert report["by_weekday_utc"]["monday"] == 2
    assert report["by_weekday_utc"]["tuesday"] == 1
    assert report["worst_peak_deviation_milli"] == 10_000


def test_excursion_analytics_empty_window(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    report = monitoring_excursions.excursion_analytics(conn, since=ts(0), until=ts(60))
    assert report["total"] == 0
    assert report["duration"]["mean_minutes"] is None
    assert report["repeat_chambers"] == []


# ---------------------------------------------------------------------------
# Escalations
# ---------------------------------------------------------------------------


def test_escalation_levels_and_roles(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    at = 1000
    # Critical, unacknowledged, 20 minutes old: level 1.
    seed_excursion(
        conn, chamber, sensor, started=at - 20, severity="critical", status="open", peak=-10_000
    )
    # Major, unacknowledged, 300 minutes old: past 4x60, level 3.
    seed_excursion(
        conn, chamber, sensor, started=at - 300, severity="major", status="open", peak=-14_000
    )
    # Major, acknowledged but still out of range at 130 minutes: level 1.
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=at - 130,
        severity="major",
        status="acknowledged",
        acknowledged=at - 120,
        acknowledged_by="sam",
        peak=-14_000,
    )
    # Minor, acknowledged, ongoing, 300 minutes: under 2x240, no escalation yet.
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=at - 300,
        severity="minor",
        status="acknowledged",
        acknowledged=at - 290,
        peak=-17_000,
    )
    # Minor, open but only 100 minutes: below threshold.
    seed_excursion(
        conn, chamber, sensor, started=at - 100, severity="minor", status="open", peak=-17_000
    )
    # Resolved long ago: never escalates.
    seed_excursion(
        conn,
        chamber,
        sensor,
        started=at - 900,
        ended=at - 800,
        severity="critical",
        status="resolved",
        peak=-9_000,
    )
    report = monitoring_excursions.escalations(
        conn, minor_minutes=240, major_minutes=60, critical_minutes=15, at=ts(at)
    )
    assert report["total"] == 3
    levels = [
        (item["severity"], item["level"], item["notify_role"]) for item in report["escalations"]
    ]
    assert levels[0] == ("major", 3, "site_manager")
    assert ("critical", 1, "shift_lead") in levels
    assert report["by_level"] == {"1": 2, "2": 0, "3": 1}
    acked = [item for item in report["escalations"] if item["status"] == "acknowledged"]
    assert acked[0]["acknowledged_by"] == "sam"
    assert acked[0]["ongoing"] is True


def test_escalation_threshold_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="critical escalation"):
        monitoring_excursions.escalations(
            conn, minor_minutes=240, major_minutes=60, critical_minutes=0, at=ts(0)
        )


# ---------------------------------------------------------------------------
# Alert rules
# ---------------------------------------------------------------------------


def warm_sensor(conn: sqlite3.Connection) -> tuple[int, int]:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    # -16C is 2C above the -18C band maximum, sustained 45 minutes.
    seed_readings(conn, sensor, [(index * 15, -16_000) for index in range(4)])
    return chamber, sensor


def test_alert_rule_fires_with_evidence(conn: sqlite3.Connection) -> None:
    warm_sensor(conn)
    rules = [
        {
            "name": "warm freezer",
            "chamber_kind": "freezer",
            "deviation_milli": 1000,
            "sustained_minutes": 30,
        }
    ]
    report = monitoring_alerts.evaluate_alerts(conn, rules, at=ts(60))
    assert report["alerts_fired"] == 1
    alert = report["alerts"][0]
    assert alert["rule"] == "warm freezer"
    assert alert["deviation_milli"] == 2_000
    assert alert["severity"] == "minor"
    assert alert["sustained_minutes_observed"] == 45
    assert alert["breach_readings"] == 4
    assert alert["direction"] == "above"


def test_alert_rule_sustained_direction_and_floor_gate(conn: sqlite3.Connection) -> None:
    warm_sensor(conn)
    too_long = [{"name": "slow", "deviation_milli": 1000, "sustained_minutes": 60}]
    assert monitoring_alerts.evaluate_alerts(conn, too_long, at=ts(60))["alerts_fired"] == 0
    wrong_way = [{"name": "cold", "deviation_milli": 1000, "direction": "below"}]
    assert monitoring_alerts.evaluate_alerts(conn, wrong_way, at=ts(60))["alerts_fired"] == 0
    floor = [{"name": "serious", "deviation_milli": 1000, "severity_floor": "major"}]
    assert monitoring_alerts.evaluate_alerts(conn, floor, at=ts(60))["alerts_fired"] == 0
    by_code = [{"name": "named", "chamber_code": "fz-01", "deviation_milli": 2000}]
    assert monitoring_alerts.evaluate_alerts(conn, by_code, at=ts(60))["alerts_fired"] == 1


def test_alert_breach_run_broken_by_in_band_reading(conn: sqlite3.Connection) -> None:
    chamber = seed_chamber(conn)
    sensor = seed_sensor(conn, chamber, "FZ-01-S1")
    seed_readings(conn, sensor, [(0, -16_000), (15, -16_000), (30, -21_000), (45, -16_000)])
    rules = [{"name": "warm", "deviation_milli": 1000, "sustained_minutes": 30}]
    report = monitoring_alerts.evaluate_alerts(conn, rules, at=ts(60))
    assert report["alerts_fired"] == 0


def test_alert_rule_validation_is_strict(conn: sqlite3.Connection) -> None:
    warm_sensor(conn)
    bad_rules: list[object] = [
        [],
        [{"deviation_milli": 1000}],
        [{"name": "x", "deviation_milli": 1000, "typo_key": 1}],
        [{"name": "x", "deviation_milli": True}],
        [{"name": "x", "deviation_milli": -5}],
        [{"name": "x", "deviation_milli": 1000, "sustained_minutes": -1}],
        [
            {
                "name": "x",
                "deviation_milli": 1000,
                "chamber_code": "FZ-01",
                "chamber_kind": "freezer",
            }
        ],
        [{"name": "x", "deviation_milli": 1000, "chamber_kind": "oven"}],
        [{"name": "x", "deviation_milli": 1000, "severity_floor": "severe"}],
        [{"name": "x", "deviation_milli": 1000, "direction": "sideways"}],
        [{"name": "dup", "deviation_milli": 1000}, {"name": "dup", "deviation_milli": 2000}],
        ["not-a-rule"],
    ]
    for rules in bad_rules:
        with pytest.raises(ValidationError):
            monitoring_alerts.validate_alert_rules(rules)
    with pytest.raises(ValidationError, match="unknown chamber"):
        monitoring_alerts.evaluate_alerts(
            conn, [{"name": "x", "chamber_code": "NOPE-1", "deviation_milli": 1000}], at=ts(60)
        )


def test_load_alert_rules_json_shapes() -> None:
    bare = monitoring_alerts.load_alert_rules_json('[{"name": "a", "deviation_milli": 1000}]')
    assert bare[0]["direction"] == "any"
    wrapped = monitoring_alerts.load_alert_rules_json(
        '{"rules": [{"name": "a", "deviation_milli": 1000, "direction": "above"}]}'
    )
    assert wrapped[0]["direction"] == "above"
    with pytest.raises(ValidationError, match="not valid JSON"):
        monitoring_alerts.load_alert_rules_json("{nope")
    with pytest.raises(ValidationError, match="unknown keys"):
        monitoring_alerts.load_alert_rules_json('{"rules": [], "extra": 1}')


def test_window_helper_uses_base_datetime() -> None:
    # Guard the fixture arithmetic the other tests rely on.
    assert isinstance(BASE, datetime)
    assert BASE.weekday() == 0
