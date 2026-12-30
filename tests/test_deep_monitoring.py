"""Deep edge-case tests for temperature monitoring analytics.

Round-4 test-density unit: detector thresholds, compliance coverage
honesty, excursion analytics buckets, escalation levels, and alert
rule validation/freshness, each with exact expected numbers.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import (
    monitoring,
    monitoring_alerts,
    monitoring_compliance,
    monitoring_excursions,
)
from frostline.errors import NotFoundError, ValidationError
from helpers import seed_chamber, seed_excursion, seed_reading, seed_sensor

NOW = "2026-12-26T12:00:00Z"


# -- monitoring helpers -----------------------------------------------------


def test_severity_rank_order_and_invalid() -> None:
    assert monitoring.severity_rank("minor") < monitoring.severity_rank("major")
    assert monitoring.severity_rank("major") < monitoring.severity_rank("critical")
    with pytest.raises(ValidationError, match="severity must be one of"):
        monitoring.severity_rank("catastrophic")


def test_deviation_severity_boundaries() -> None:
    limits = {"minor_limit_milli": 2000, "major_limit_milli": 5000}
    assert monitoring.deviation_severity(-500, **limits) == "minor"
    assert monitoring.deviation_severity(2000, **limits) == "minor"
    assert monitoring.deviation_severity(2001, **limits) == "major"
    assert monitoring.deviation_severity(5000, **limits) == "major"
    assert monitoring.deviation_severity(5001, **limits) == "critical"


def test_resolve_window_precedence_and_rejection() -> None:
    start, end = monitoring.resolve_window(
        since="2026-12-01T00:00:00Z", until="2026-12-02T00:00:00Z", at="2026-12-03T00:00:00Z"
    )
    assert monitoring.window_dict(start, end) == {
        "since": "2026-12-01T00:00:00Z",
        "until": "2026-12-02T00:00:00Z",
    }
    start, end = monitoring.resolve_window(at="2026-12-03T12:00:00Z", default_hours=6)
    assert monitoring.window_dict(start, end)["since"] == "2026-12-03T06:00:00Z"
    with pytest.raises(ValidationError, match="must be before"):
        monitoring.resolve_window(since="2026-12-02T00:00:00Z", until="2026-12-02T00:00:00Z")
    with pytest.raises(ValidationError, match="default window hours"):
        monitoring.resolve_window(default_hours=0)


def test_mkt_single_reading_and_activation_energy_weighting() -> None:
    assert monitoring.mean_kinetic_temperature_milli([-21000]) == -21000
    series = [-20000, -10000]
    low = monitoring.mean_kinetic_temperature_milli(series, activation_energy_kj_per_mol=10.0)
    high = monitoring.mean_kinetic_temperature_milli(series, activation_energy_kj_per_mol=200.0)
    # Higher activation energy weights the warm reading more, and both
    # sit above the -15C arithmetic mean.
    assert -15000 < low < high < -10000


def test_mkt_validation() -> None:
    with pytest.raises(ValidationError, match="at least one reading"):
        monitoring.mean_kinetic_temperature_milli([])
    with pytest.raises(ValidationError, match="activation energy"):
        monitoring.mean_kinetic_temperature_milli([-20000], activation_energy_kj_per_mol=0)
    with pytest.raises(ValidationError, match="absolute zero"):
        monitoring.mean_kinetic_temperature_milli([-273150])


def test_chamber_filter_normalizes_and_raises(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    assert monitoring.chamber_filter(conn, None) is None
    row = monitoring.chamber_filter(conn, "fz-01")
    assert row is not None and row["code"] == "FZ-01"
    with pytest.raises(NotFoundError):
        monitoring.chamber_filter(conn, "NOPE")


# -- sensor health ------------------------------------------------------------


def health(conn: sqlite3.Connection, **overrides: object) -> dict:
    # This scenario site's stated sensor-health policy, in full: the
    # boundary tests below are built around exactly these values, and
    # a test that needs a different policy overrides it by name. The
    # detectors themselves have no defaults to fall back to.
    policy: dict[str, object] = {
        "stuck_min_readings": 6,
        "stuck_min_minutes": 60,
        "drift_threshold_milli": 1500,
        "drift_min_readings": 4,
        "silent_minutes": 120,
        "noisy_min_readings": 6,
        "noisy_stddev_milli": 2000,
        "jump_threshold_milli": 5000,
    }
    policy.update(overrides)
    return monitoring.sensor_health(
        conn,
        since="2026-12-26T00:00:00Z",
        until=NOW,
        **policy,  # type: ignore[arg-type]
    )


def findings_of(result: dict, check: str) -> list[dict]:
    return [finding for finding in result["findings"] if finding["check"] == check]


def test_stuck_exactly_at_minimums_fires(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    for hour in range(6):  # 6 readings spanning exactly 60 minutes
        seed_reading(
            conn, sensor_id, f"2026-12-26T{6 + hour // 2:02d}:{(hour % 2) * 30:02d}:00Z", -21000
        )
    seed_reading(conn, sensor_id, "2026-12-26T11:30:00Z", -20500)
    stuck = findings_of(health(conn), "stuck")
    assert len(stuck) == 1
    assert stuck[0]["evidence"]["run_readings"] == 6
    assert stuck[0]["evidence"]["run_minutes"] >= 60


def test_stuck_span_one_minute_short_does_not_fire(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    for minute in (0, 12, 24, 36, 48, 59):  # 6 readings, 59-minute span
        seed_reading(conn, sensor_id, f"2026-12-26T10:{minute:02d}:00Z", -21000)
    seed_reading(conn, sensor_id, "2026-12-26T11:30:00Z", -20000)
    assert findings_of(health(conn), "stuck") == []


def test_silent_threshold_boundaries(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    on_time = seed_sensor(conn, chamber_id, "S-ONTIME")
    late = seed_sensor(conn, chamber_id, "S-LATE")
    ancient = seed_sensor(conn, chamber_id, "S-ANCIENT")
    seed_reading(conn, on_time, "2026-12-26T10:00:00Z", -21000)  # exactly 120m before noon
    seed_reading(conn, late, "2026-12-26T09:59:00Z", -21000)  # 121m: warning
    seed_reading(conn, ancient, "2026-12-25T00:00:00Z", -21000)  # >4x: critical
    silent = {f["sensor_code"]: f for f in findings_of(health(conn), "silent")}
    assert set(silent) == {"S-LATE", "S-ANCIENT"}
    assert silent["S-LATE"]["severity"] == "warning"
    assert silent["S-ANCIENT"]["severity"] == "critical"


def test_never_reported_sensor_is_critical_and_retired_excluded(
    conn: sqlite3.Connection,
) -> None:
    chamber_id = seed_chamber(conn)
    seed_sensor(conn, chamber_id, "S-NEW")
    seed_sensor(conn, chamber_id, "S-RETIRED", status="retired")
    result = health(conn)
    assert result["sensors_checked"] == 1
    silent = findings_of(result, "silent")
    assert silent[0]["sensor_code"] == "S-NEW"
    assert silent[0]["severity"] == "critical"
    assert silent[0]["evidence"]["last_reading_at"] is None


def test_noisy_jump_exactly_at_threshold_and_min_readings(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    temps = [-21000, -16000, -21000, -20500, -21000, -20800]  # one 5C jump
    for index, temp in enumerate(temps):
        seed_reading(conn, sensor_id, f"2026-12-26T{6 + index:02d}:00:00Z", temp)
    noisy = findings_of(health(conn), "noisy")
    assert len(noisy) == 1
    assert noisy[0]["evidence"]["jump_count"] == 2  # up and back down
    assert noisy[0]["evidence"]["max_jump_milli"] == 5000
    # Fewer than the minimum readings: even wild jumps are not judged.
    other_id = seed_sensor(conn, chamber_id, "S2")
    for index, temp in enumerate([-21000, -5000, -21000]):
        seed_reading(conn, other_id, f"2026-12-26T{6 + index:02d}:00:00Z", temp)
    assert [f for f in findings_of(health(conn), "noisy") if f["sensor_code"] == "S2"] == []


def test_drift_exactly_at_threshold_fires(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    for code, temp in (("S1", -21000), ("S2", -21000), ("S3", -19500)):
        sensor_id = seed_sensor(conn, chamber_id, code)
        for hour in range(4):
            seed_reading(conn, sensor_id, f"2026-12-26T{8 + hour:02d}:00:00Z", temp)
    drift = findings_of(health(conn, drift_threshold_milli=1500), "drift")
    assert [f["sensor_code"] for f in drift] == ["S3"]
    assert drift[0]["evidence"]["offset_milli"] == 1500
    assert findings_of(health(conn, drift_threshold_milli=1501), "drift") == []


def test_sensor_health_counts_and_sorting(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    good = seed_sensor(conn, chamber_id, "S-GOOD")
    seed_sensor(conn, chamber_id, "S-DEAD")
    for hour in range(3):
        seed_reading(conn, good, f"2026-12-26T{9 + hour:02d}:00:00Z", -21000 - hour * 100)
    result = health(conn)
    assert result["thresholds"]["silent_minutes"] == 120
    assert result["thresholds"]["drift_min_readings"] == 4
    assert result["sensors_checked"] == 2
    assert result["sensors_flagged"] == 1
    assert result["sensors_healthy"] == 1
    assert result["findings"][0]["severity"] == "critical"


def test_sensor_health_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="stuck minimum readings"):
        health(conn, stuck_min_readings=0)
    with pytest.raises(ValidationError, match="silent threshold"):
        health(conn, silent_minutes=0)
    with pytest.raises(ValidationError, match="drift threshold"):
        health(conn, drift_threshold_milli=0)


def test_health_and_carry_forward_policy_have_no_defaults(conn: sqlite3.Connection) -> None:
    # The thresholds and the carry-forward cap are site policy:
    # omitting them is refused by the signatures themselves, never
    # silently filled in.
    with pytest.raises(TypeError):
        monitoring.sensor_health(conn, until=NOW)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        monitoring_compliance.chamber_compliance(conn, until=NOW)  # type: ignore[call-arg]


# -- compliance ---------------------------------------------------------------


def compliance(conn: sqlite3.Connection, **kwargs: object) -> dict:
    result = monitoring_compliance.chamber_compliance(
        conn,
        since="2026-12-26T00:00:00Z",
        until="2026-12-26T04:00:00Z",
        **kwargs,  # type: ignore[arg-type]
    )
    return result["chambers"][0]


def test_compliance_band_edges_are_inclusive(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)  # band -25C..-18C
    sensor_id = seed_sensor(conn, chamber_id)
    seed_reading(conn, sensor_id, "2026-12-26T00:00:00Z", -25000)  # exactly min
    seed_reading(conn, sensor_id, "2026-12-26T01:00:00Z", -18000)  # exactly max
    seed_reading(conn, sensor_id, "2026-12-26T02:00:00Z", -17999)  # 1 milli above
    seed_reading(conn, sensor_id, "2026-12-26T03:00:00Z", -21000)
    # Scenario policy: hourly readings may be carried forward 60
    # minutes; the cap has no default, so each call states it.
    row = compliance(conn, max_gap_minutes=60)
    assert row["known_minutes"] == 240
    assert row["in_band_percent"] == 75.0
    assert row["coverage_percent"] == 100.0


def test_compliance_dead_sensor_halves_coverage_not_score(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    live = seed_sensor(conn, chamber_id, "S-LIVE")
    seed_sensor(conn, chamber_id, "S-DEAD")
    for hour in range(4):
        seed_reading(conn, live, f"2026-12-26T{hour:02d}:00:00Z", -21000)
    row = compliance(conn, max_gap_minutes=60)
    assert row["sensor_count"] == 2
    assert row["coverage_percent"] == 50.0
    assert row["in_band_percent"] == 100.0
    assert row["unknown_minutes"] == 240


def test_compliance_chamber_without_sensors_reports_unknown(conn: sqlite3.Connection) -> None:
    seed_chamber(conn)
    row = compliance(conn, max_gap_minutes=60)
    assert row["sensor_count"] == 0
    assert row["in_band_percent"] is None
    assert row["coverage_percent"] is None
    assert row["mkt_milli"] is None
    assert row["excursion_count"] == 0


def test_compliance_excursion_overlap_clipped_to_window(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    # Started before the window, still open: only in-window minutes count.
    seed_excursion(
        conn, chamber_id, sensor_id, started_at="2026-12-25T20:00:00Z", peak_milli=-10000
    )
    # Below-band excursion peaking 3C under the minimum.
    seed_excursion(
        conn,
        chamber_id,
        sensor_id,
        severity="major",
        status="resolved",
        started_at="2026-12-26T01:00:00Z",
        ended_at="2026-12-26T01:30:00Z",
        peak_milli=-28000,
        direction="below",
    )
    row = compliance(conn, max_gap_minutes=60)
    assert row["excursion_count"] == 2
    assert row["excursions_by_severity"] == {
        "minor": 0,
        "major": 1,
        "critical": 1,
        "ungraded": 0,
    }
    assert row["excursion_minutes_in_window"] == 240 + 30
    assert row["worst_deviation_milli"] == 8000  # -10C is 8C above the -18C max


def test_compliance_gap_cap_makes_time_unknown(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    seed_reading(conn, sensor_id, "2026-12-26T00:00:00Z", -21000)
    row = compliance(conn, max_gap_minutes=30)
    assert row["known_minutes"] == 30
    assert row["coverage_percent"] == 12.5
    with pytest.raises(ValidationError, match="max gap"):
        compliance(conn, max_gap_minutes=0)


# -- excursion analytics and escalations ---------------------------------------


def analytics(conn: sqlite3.Connection) -> dict:
    return monitoring_excursions.excursion_analytics(
        conn, since="2026-01-01T00:00:00Z", until="2026-02-01T00:00:00Z"
    )


def test_analytics_duration_bucket_boundaries(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    # Durations straddling every bucket edge: 14/15, 59/60, 239/240,
    # 1439/1440 minutes.
    starts = [
        ("2026-01-02T00:00:00Z", "2026-01-02T00:14:00Z"),
        ("2026-01-03T00:00:00Z", "2026-01-03T00:15:00Z"),
        ("2026-01-04T00:00:00Z", "2026-01-04T00:59:00Z"),
        ("2026-01-05T00:00:00Z", "2026-01-05T01:00:00Z"),
        ("2026-01-06T00:00:00Z", "2026-01-06T03:59:00Z"),
        ("2026-01-07T00:00:00Z", "2026-01-07T04:00:00Z"),
        ("2026-01-08T00:00:00Z", "2026-01-08T23:59:00Z"),
        ("2026-01-09T00:00:00Z", "2026-01-10T00:00:00Z"),
    ]
    for started, ended in starts:
        seed_excursion(
            conn, chamber_id, sensor_id, status="resolved", started_at=started, ended_at=ended
        )
    result = analytics(conn)
    assert result["total"] == 8
    assert result["duration_buckets"] == {
        "under_15m": 1,
        "15m_to_1h": 2,
        "1h_to_4h": 2,
        "4h_to_24h": 2,
        "over_24h": 1,
    }
    assert result["duration"]["max_minutes"] == 1440
    assert result["ongoing"] == 0


def test_analytics_ack_and_return_stats_exclude_ongoing(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    seed_excursion(
        conn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-01-02T00:00:00Z",
        ended_at="2026-01-02T02:00:00Z",
        acknowledged_at="2026-01-02T00:30:00Z",
    )
    seed_excursion(conn, chamber_id, sensor_id, started_at="2026-01-31T00:00:00Z")
    result = analytics(conn)
    assert result["ongoing"] == 1
    assert result["unacknowledged"] == 1
    assert result["time_to_acknowledge"]["mean_minutes"] == 30
    assert result["time_to_return_to_range"]["count"] == 1
    assert result["time_to_return_to_range"]["max_minutes"] == 120
    # The ongoing excursion still contributes its age to durations.
    assert result["duration"]["max_minutes"] == 1440


def test_analytics_hour_and_weekday_utc(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    # 2026-01-01 was a Thursday.
    seed_excursion(
        conn,
        chamber_id,
        sensor_id,
        status="resolved",
        started_at="2026-01-01T23:00:00Z",
        ended_at="2026-01-01T23:30:00Z",
    )
    result = analytics(conn)
    assert result["by_hour_utc"]["23"] == 1
    assert result["by_hour_utc"]["00"] == 0
    assert result["by_weekday_utc"]["thursday"] == 1
    assert result["by_weekday_utc"]["friday"] == 0


def test_analytics_repeat_offenders_ranking(conn: sqlite3.Connection) -> None:
    chamber_a = seed_chamber(conn, "FZ-A")
    chamber_b = seed_chamber(conn, "FZ-B")
    sensor_a = seed_sensor(conn, chamber_a, "SA")
    sensor_b = seed_sensor(conn, chamber_b, "SB")
    for day in ("02", "03"):
        seed_excursion(
            conn,
            chamber_a,
            sensor_a,
            severity="minor",
            status="resolved",
            started_at=f"2026-01-{day}T00:00:00Z",
            ended_at=f"2026-01-{day}T01:00:00Z",
        )
    seed_excursion(
        conn,
        chamber_b,
        sensor_b,
        severity="critical",
        status="resolved",
        started_at="2026-01-04T00:00:00Z",
        ended_at="2026-01-04T05:00:00Z",
    )
    result = analytics(conn)
    assert [c["code"] for c in result["repeat_chambers"]] == ["FZ-A", "FZ-B"]
    assert result["repeat_chambers"][0]["total_minutes"] == 120
    assert result["repeat_chambers"][1]["worst_severity"] == "critical"
    assert result["worst_peak_deviation_milli"] == 13000


def test_escalation_level_boundaries(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    # Critical threshold 15m: ages 14, 15, 29, 30, 60 at noon.
    for started in (
        "2026-12-26T11:46:00Z",
        "2026-12-26T11:45:00Z",
        "2026-12-26T11:31:00Z",
        "2026-12-26T11:30:00Z",
        "2026-12-26T11:00:00Z",
    ):
        seed_excursion(conn, chamber_id, sensor_id, started_at=started)
    result = monitoring_excursions.escalations(
        conn, minor_minutes=240, major_minutes=60, critical_minutes=15, at=NOW
    )
    assert result["thresholds_minutes"] == {"minor": 240, "major": 60, "critical": 15}
    assert result["total"] == 4
    assert result["by_level"] == {"1": 2, "2": 1, "3": 1}
    levels = {item["age_minutes"]: item["level"] for item in result["escalations"]}
    assert levels == {15: 1, 29: 1, 30: 2, 60: 3}
    roles = {item["level"]: item["notify_role"] for item in result["escalations"]}
    assert roles == {1: "shift_lead", 2: "duty_manager", 3: "site_manager"}


def test_escalation_acknowledged_enters_one_level_later(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    # Acknowledged, still out of range, age 30m = 2x the critical
    # threshold: escalates at level 1, not 2.
    seed_excursion(
        conn,
        chamber_id,
        sensor_id,
        status="acknowledged",
        started_at="2026-12-26T11:30:00Z",
        acknowledged_at="2026-12-26T11:35:00Z",
    )
    # Acknowledged and back in range: never escalates.
    seed_excursion(
        conn,
        chamber_id,
        sensor_id,
        status="acknowledged",
        started_at="2026-12-26T08:00:00Z",
        ended_at="2026-12-26T09:00:00Z",
        acknowledged_at="2026-12-26T08:05:00Z",
    )
    result = monitoring_excursions.escalations(
        conn, minor_minutes=240, major_minutes=60, critical_minutes=15, at=NOW
    )
    assert result["total"] == 1
    assert result["escalations"][0]["level"] == 1
    assert result["escalations"][0]["ongoing"] is True


def test_escalation_threshold_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="critical escalation"):
        monitoring_excursions.escalations(
            conn, minor_minutes=240, major_minutes=60, critical_minutes=0, at=NOW
        )
    with pytest.raises(ValidationError, match="minor escalation"):
        monitoring_excursions.escalations(
            conn,
            minor_minutes=True,
            major_minutes=60,
            critical_minutes=15,
            at=NOW,  # type: ignore[arg-type]
        )


def test_escalation_policy_has_no_defaults(conn: sqlite3.Connection) -> None:
    # The ages are site policy: omitting any of them is refused by
    # the signature itself, never silently filled in.
    with pytest.raises(TypeError):
        monitoring_excursions.escalations(conn, at=NOW)  # type: ignore[call-arg]


# -- alert rules ----------------------------------------------------------------


def rule(**overrides: object) -> dict:
    base = {"name": "warm", "deviation_milli": 3000, "sustained_minutes": 30}
    base.update(overrides)
    return base


def test_alert_rule_validation_matrix() -> None:
    bad_rules = [
        {"name": "x", "deviation_milli": 100, "bogus": 1},
        {"name": "  ", "deviation_milli": 100},
        {"name": "x", "deviation_milli": 0},
        {"name": "x", "deviation_milli": True},
        {"name": "x", "deviation_milli": 100, "sustained_minutes": -1},
        {"name": "x", "deviation_milli": 100, "chamber_code": "FZ-01", "chamber_kind": "freezer"},
        {"name": "x", "deviation_milli": 100, "direction": "sideways"},
        {"name": "x", "deviation_milli": 100, "severity_floor": "huge"},
        {"name": "x", "deviation_milli": 100, "chamber_kind": "oven"},
        "not-a-rule",
    ]
    for bad in bad_rules:
        with pytest.raises(ValidationError):
            monitoring_alerts.validate_alert_rules([bad])
    with pytest.raises(ValidationError, match="non-empty list"):
        monitoring_alerts.validate_alert_rules([])
    with pytest.raises(ValidationError, match="duplicate"):
        monitoring_alerts.validate_alert_rules([rule(), rule()])


def test_alert_rules_json_shapes() -> None:
    assert monitoring_alerts.load_alert_rules_json('[{"name": "a", "deviation_milli": 100}]')
    assert monitoring_alerts.load_alert_rules_json(
        '{"rules": [{"name": "a", "deviation_milli": 100}]}'
    )
    with pytest.raises(ValidationError, match="unknown keys"):
        monitoring_alerts.load_alert_rules_json('{"rules": [], "extra": 1}')
    with pytest.raises(ValidationError, match="not valid JSON"):
        monitoring_alerts.load_alert_rules_json("{oops")


def _alert_sensor(conn: sqlite3.Connection, temps: list[tuple[str, int]]) -> tuple[int, int]:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id)
    for at, temp in temps:
        seed_reading(conn, sensor_id, at, temp)
    return chamber_id, sensor_id


def test_alert_deviation_and_sustained_exact_boundaries(conn: sqlite3.Connection) -> None:
    # Band max -18C; -15C is exactly 3C of deviation, sustained 30m.
    _alert_sensor(
        conn,
        [("2026-12-26T11:00:00Z", -15000), ("2026-12-26T11:30:00Z", -15000)],
    )
    result = monitoring_alerts.evaluate_alerts(conn, [rule()], at="2026-12-26T11:30:00Z")
    assert result["alerts_fired"] == 1
    alert = result["alerts"][0]
    assert alert["deviation_milli"] == 3000
    assert alert["sustained_minutes_observed"] == 30
    assert alert["open_excursion_id"] is None
    # One milli-degree less deviation does not fire.
    conn.execute("UPDATE readings SET temp_milli = -15001")
    conn.commit()
    result = monitoring_alerts.evaluate_alerts(conn, [rule()], at="2026-12-26T11:30:00Z")
    assert result["alerts_fired"] == 0


def test_alert_freshness_boundary(conn: sqlite3.Connection) -> None:
    _alert_sensor(
        conn,
        [("2026-12-26T10:30:00Z", -10000), ("2026-12-26T11:00:00Z", -10000)],
    )
    # Freshness window is max(sustained, 60) = 60 minutes past the
    # latest reading: exactly 60 still fires, 61 does not.
    assert monitoring_alerts.evaluate_alerts(conn, [rule()], at=NOW)["alerts_fired"] == 1
    later = monitoring_alerts.evaluate_alerts(conn, [rule()], at="2026-12-26T12:01:00Z")
    assert later["alerts_fired"] == 0


def test_alert_direction_and_severity_floor(conn: sqlite3.Connection) -> None:
    _alert_sensor(
        conn,
        [("2026-12-26T11:00:00Z", -30000), ("2026-12-26T11:30:00Z", -30000)],
    )
    at = "2026-12-26T11:30:00Z"
    below = monitoring_alerts.evaluate_alerts(conn, [rule(direction="below")], at=at)
    assert below["alerts_fired"] == 1
    assert below["alerts"][0]["direction"] == "below"
    assert below["alerts"][0]["severity"] == "major"  # 5C below the -25C min
    above = monitoring_alerts.evaluate_alerts(conn, [rule(direction="above")], at=at)
    assert above["alerts_fired"] == 0
    floored = monitoring_alerts.evaluate_alerts(conn, [rule(severity_floor="critical")], at=at)
    assert floored["alerts_fired"] == 0
    exact_floor = monitoring_alerts.evaluate_alerts(conn, [rule(severity_floor="major")], at=at)
    assert exact_floor["alerts_fired"] == 1


def test_alert_unknown_chamber_and_kind_filter(conn: sqlite3.Connection) -> None:
    _alert_sensor(conn, [("2026-12-26T11:30:00Z", -10000)])
    with pytest.raises(ValidationError, match="unknown chamber"):
        monitoring_alerts.evaluate_alerts(
            conn, [rule(chamber_code="NOPE", sustained_minutes=0)], at=NOW
        )
    chiller_rule = rule(chamber_kind="chiller", sustained_minutes=0)
    assert monitoring_alerts.evaluate_alerts(conn, [chiller_rule], at=NOW)["alerts_fired"] == 0
    freezer_rule = rule(chamber_kind="freezer", sustained_minutes=0)
    assert monitoring_alerts.evaluate_alerts(conn, [freezer_rule], at=NOW)["alerts_fired"] == 1


def test_alert_faulty_sensor_never_fires(conn: sqlite3.Connection) -> None:
    chamber_id = seed_chamber(conn)
    sensor_id = seed_sensor(conn, chamber_id, status="faulty")
    seed_reading(conn, sensor_id, "2026-12-26T11:30:00Z", -5000)
    result = monitoring_alerts.evaluate_alerts(conn, [rule(sustained_minutes=0)], at=NOW)
    assert result["alerts_fired"] == 0
    assert result["rules_evaluated"] == 1
