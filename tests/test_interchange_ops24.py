"""Snapshot v29 completeness: calibration reminder rules and assignments."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import calibremind, chambers, interchange, observability, transfer
from frostline import db as db_module
from frostline.errors import ValidationError

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def seed_ops24(conn: sqlite3.Connection) -> None:
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    # Calibrated 2026-07-15: the 180-day rule falls due 2027-01-11.
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="TEMP-01", last_calibrated_at="2026-07-15T00:00:00Z"
    )
    chambers.add_sensor(conn, chamber_code="FZ-01", code="TEMP-02")
    chambers.add_sensor(
        conn, chamber_code="FZ-01", code="HUM-01", last_calibrated_at="2026-01-01T00:00:00Z"
    )
    calibremind.create_rule(
        conn, "TEMPERATURE", 180, warn_before_days=30, note="Probe check", actor="ops"
    )
    # A parked seasonal rule restores parked and reminds nobody.
    calibremind.create_rule(conn, "HUMIDITY", 90, warn_before_days=14, enabled=False, actor="ops")
    calibremind.assign_sensor(conn, "TEMP-01", "TEMPERATURE", actor="ops")
    calibremind.assign_sensor(conn, "TEMP-02", "TEMPERATURE", actor="ops")
    calibremind.assign_sensor(conn, "HUM-01", "HUMIDITY", actor="ops")


def test_snapshot_v29_round_trip_ops24(conn: sqlite3.Connection) -> None:
    seed_ops24(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    assert snapshot["counts"]["calibration_reminder_rules"] == 2
    assert snapshot["counts"]["calibration_reminder_assignments"] == 3
    assert snapshot["calibration_reminder_rules"][0]["sensor_type"] == "HUMIDITY"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["calibration_reminder_rules"]["created"] == 2
        assert summary["counts"]["calibration_reminder_assignments"]["created"] == 3

        restored = interchange.export_snapshot(fresh)
        assert restored["calibration_reminder_rules"] == snapshot["calibration_reminder_rules"]
        assert (
            restored["calibration_reminder_assignments"]
            == snapshot["calibration_reminder_assignments"]
        )
        assert calibremind.get_rule(fresh, "HUMIDITY")["enabled"] is False
        # Never calibrated first, then the in-window probe; the parked
        # humidity rule reminds nobody.
        due = calibremind.due_list(fresh, at="2026-12-28T00:00:00Z")
        assert [entry["sensor_code"] for entry in due] == ["TEMP-02", "TEMP-01"]
        assert due[1]["due_at"] == "2027-01-11T00:00:00Z"

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["calibration_reminder_rules"]["updated"] == 2
        assert converged["counts"]["calibration_reminder_assignments"]["updated"] == 3

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["calibration_reminder_rules"]["skipped"] == 2
        assert skipped["counts"]["calibration_reminder_assignments"]["skipped"] == 3

        # A reworded, retimed rule and a moved assignment overwrite
        # under update.
        moved = copy.deepcopy(snapshot)
        for row in moved["calibration_reminder_rules"]:
            if row["sensor_type"] == "TEMPERATURE":
                row["note"] = "Probe check twice a year"
                row["interval_days"] = 365
        for row in moved["calibration_reminder_assignments"]:
            if row["sensor_code"] == "TEMP-02":
                row["sensor_type"] = "HUMIDITY"
        summary = interchange.import_snapshot(fresh, moved, on_conflict="update")
        assert summary["applied"] is True, summary["errors"]
        rule = calibremind.get_rule(fresh, "TEMPERATURE")
        assert rule["note"] == "Probe check twice a year"
        assert rule["interval_days"] == 365
        assignments = {
            a["sensor_code"]: a["sensor_type"] for a in calibremind.list_assignments(fresh)
        }
        assert assignments["TEMP-02"] == "HUMIDITY"
    finally:
        fresh.close()


def test_snapshot_v28_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 28,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    assert summary["counts"]["calibration_reminder_rules"]["created"] == 0
    assert summary["counts"]["calibration_reminder_assignments"]["created"] == 0


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops24_rule_guards(conn: sqlite3.Connection) -> None:
    seed_ops24(conn)
    snapshot = interchange.export_snapshot(conn)

    def lowercase_type(document: dict) -> None:
        document["calibration_reminder_rules"][0]["sensor_type"] = "humidity"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_type)

    def interval_zero(document: dict) -> None:
        document["calibration_reminder_rules"][0]["interval_days"] = 0

    assert "interval" in _rejected_fresh(snapshot, interval_zero)

    def interval_missing(document: dict) -> None:
        del document["calibration_reminder_rules"][0]["interval_days"]

    assert "interval_days is required" in _rejected_fresh(snapshot, interval_missing)

    def warn_missing(document: dict) -> None:
        del document["calibration_reminder_rules"][0]["warn_before_days"]

    assert "warn_before_days is required" in _rejected_fresh(snapshot, warn_missing)

    def warn_exceeds_interval(document: dict) -> None:
        document["calibration_reminder_rules"][0]["warn_before_days"] = 91

    assert "cannot exceed the interval" in _rejected_fresh(snapshot, warn_exceeds_interval)

    def warn_too_large(document: dict) -> None:
        document["calibration_reminder_rules"][1]["warn_before_days"] = 366

    assert "warn-before" in _rejected_fresh(snapshot, warn_too_large)

    def enabled_not_flag(document: dict) -> None:
        document["calibration_reminder_rules"][0]["enabled"] = 2

    assert _rejected_fresh(snapshot, enabled_not_flag)

    def padded_note(document: dict) -> None:
        for row in document["calibration_reminder_rules"]:
            if row["note"]:
                row["note"] = f" {row['note']} "

    assert "not canonical" in _rejected_fresh(snapshot, padded_note)

    def invisible_note(document: dict) -> None:
        document["calibration_reminder_rules"][1]["note"] = "seasonal\u200b"

    assert _rejected_fresh(snapshot, invisible_note)

    def lookalike_actor(document: dict) -> None:
        document["calibration_reminder_rules"][0]["created_by"] = "\u212aevin"

    assert _rejected_fresh(snapshot, lookalike_actor)

    def updated_before_created(document: dict) -> None:
        document["calibration_reminder_rules"][0]["updated_at"] = "2020-01-01T00:00:00Z"

    assert "updated before it was created" in _rejected_fresh(snapshot, updated_before_created)


def test_snapshot_ops24_assignment_guards(conn: sqlite3.Connection) -> None:
    seed_ops24(conn)
    snapshot = interchange.export_snapshot(conn)

    def unknown_rule(document: dict) -> None:
        document["calibration_reminder_assignments"][0]["sensor_type"] = "PRESSURE"

    assert "no reminder rule" in _rejected_fresh(snapshot, unknown_rule)

    def unknown_sensor(document: dict) -> None:
        document["calibration_reminder_assignments"][0]["sensor_code"] = "GHOST-01"

    assert "not in the sensor register" in _rejected_fresh(snapshot, unknown_sensor)

    def lowercase_sensor(document: dict) -> None:
        document["calibration_reminder_assignments"][0]["sensor_code"] = "hum-01"

    assert "not canonical" in _rejected_fresh(snapshot, lowercase_sensor)


def test_snapshot_ops24_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops24(conn)
    snapshot = interchange.export_snapshot(conn)
    conn.execute("DROP TABLE calibration_reminder_assignments")
    conn.execute("DROP TABLE calibration_reminder_rules")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    assert exported["calibration_reminder_rules"] == []
    assert exported["calibration_reminder_assignments"] == []
    with pytest.raises(ValidationError, match="calibration_reminder_rules"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="calibration_reminder_rules"):
        transfer.export_csv(conn, "calibration_reminder_rules")
    with pytest.raises(ValidationError, match="calibration_reminder_assignments"):
        transfer.export_csv(conn, "calibration_reminder_assignments")
    # Doctor and health skip the absent tables instead of crashing.
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "calibration_reminder_incoherent" not in names
    assert "calibration_reminder_assignment_retired" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"] for check in health["checks"]}
    assert "calibration_reminders_alerts" not in checks


def test_ops24_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops24(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "calibration_reminder_incoherent" not in names
    assert "calibration_reminder_assignment_retired" not in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["calibration_reminders_alerts"]["status"] == "ok"

    text = transfer.export_csv(conn, "calibration_reminder_rules")
    assert text.splitlines()[0].startswith("sensor_type,interval_days,warn_before_days")
    assert "TEMPERATURE,180,30" in text
    assert len(text.splitlines()) == 3
    text = transfer.export_csv(conn, "calibration_reminder_assignments")
    assert text.splitlines()[0].startswith("sensor_code,sensor_type")
    assert "TEMP-01,TEMPERATURE" in text
    assert len(text.splitlines()) == 4

    # An assignment on a retired sensor needs attention.
    chambers.set_sensor_status(conn, "HUM-01", status="retired")
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "calibration_reminder_assignment_retired" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["calibration_reminders_alerts"]["status"] == "degraded"
    assert checks["calibration_reminders_alerts"]["retired_assignments"] == 1

    # Corrupt the data the way hand edits could: a padded note, a
    # case-fold twin rule, an assignment for a sensor that is gone,
    # and one naming a rule that does not exist.
    conn.executescript(
        """
        UPDATE calibration_reminder_rules SET note = ' Probe check '
        WHERE sensor_type = 'TEMPERATURE';
        INSERT INTO calibration_reminder_rules (sensor_type, interval_days,
            warn_before_days, note, enabled, created_at, created_by,
            updated_at, updated_by)
        VALUES ('temperature', 180, 30, '', 1, '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        INSERT INTO calibration_reminder_assignments (sensor_code,
            sensor_type, created_at, created_by, updated_at, updated_by)
        VALUES ('GHOST-01', 'TEMPERATURE', '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        INSERT INTO calibration_reminder_assignments (sensor_code,
            sensor_type, created_at, created_by, updated_at, updated_by)
        VALUES ('TEMP-09', 'PRESSURE', '2026-12-26T00:00:00Z',
            'ops', '2026-12-26T00:00:00Z', 'ops');
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "calibration_reminder_incoherent" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    # Padded note, twin shape plus both twin rows, the ghost sensor,
    # and the rule-less assignment's missing rule and sensor.
    assert checks["calibration_reminders_alerts"]["incoherent_reminders"] == 7
