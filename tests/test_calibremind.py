"""Service tests for sensor calibration reminder rules."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import calibremind, chambers
from frostline.calibremind_schema import apply_calibremind_schema
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError

AT = "2026-12-28T00:00:00Z"


@pytest.fixture()
def cconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_calibremind_schema(conn)
    chambers.create_chamber(
        conn,
        code="FZ-01",
        name="Freezer one",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
    )
    yield conn


def _sensor(
    conn: sqlite3.Connection,
    code: str,
    *,
    last: str | None = None,
    due: str | None = None,
) -> None:
    chambers.add_sensor(
        conn,
        chamber_code="FZ-01",
        code=code,
        last_calibrated_at=last,
        calibration_due_at=due,
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS calibration_reminder_assignments")
    conn.execute("DROP TABLE IF EXISTS calibration_reminder_rules")
    conn.commit()
    with pytest.raises(DatabaseError, match="calibration reminder tables are missing"):
        calibremind.create_rule(conn, "TEMPERATURE", 180)
    apply_calibremind_schema(conn)
    apply_calibremind_schema(conn)  # second apply is a no-op
    created = calibremind.create_rule(conn, "temperature", 180, note="  Probe  ")
    assert created["sensor_type"] == "TEMPERATURE"
    assert created["warn_before_days"] == 30
    assert created["note"] == "Probe"
    assert created["enabled"] is True


def test_create_conflict_validation_and_audit(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180, warn_before_days=30, actor="ops")
    with pytest.raises(ConflictError, match="already has"):
        calibremind.create_rule(cconn, "temperature", 90)
    with pytest.raises(ValidationError, match="interval"):
        calibremind.create_rule(cconn, "HUMIDITY", 0)
    with pytest.raises(ValidationError, match="warn-before"):
        calibremind.create_rule(cconn, "HUMIDITY", 90, warn_before_days=91)
    with pytest.raises(ValidationError, match="warn-before"):
        calibremind.create_rule(cconn, "HUMIDITY", 90, warn_before_days=True)  # type: ignore[arg-type]
    audit = cconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'calibration_reminder_rule'"
    ).fetchall()
    assert [(row["action"], row["entity_id"]) for row in audit] == [
        ("calibration_reminder.created", "TEMPERATURE")
    ]


def test_update_noop_and_warn_rejudged(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180, warn_before_days=30)
    noop = calibremind.update_rule(cconn, "TEMPERATURE", interval_days=180)
    assert noop["changed"] == []
    changed = calibremind.update_rule(cconn, "TEMPERATURE", interval_days=365, enabled=False)
    assert changed["changed"] == ["interval_days", "enabled"]
    assert changed["enabled"] is False
    # Shrinking the interval under the stored warning window refuses.
    with pytest.raises(ValidationError, match="warn-before"):
        calibremind.update_rule(cconn, "TEMPERATURE", interval_days=14)
    with pytest.raises(NotFoundError):
        calibremind.update_rule(cconn, "PRESSURE", interval_days=30)


def test_assign_reassign_unassign_and_delete_guard(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180)
    calibremind.create_rule(cconn, "HUMIDITY", 90)
    _sensor(cconn, "TEMP-01")
    with pytest.raises(NotFoundError):
        calibremind.assign_sensor(cconn, "TEMP-01", "PRESSURE")
    with pytest.raises(NotFoundError):
        calibremind.assign_sensor(cconn, "GHOST-01", "TEMPERATURE")
    assigned = calibremind.assign_sensor(cconn, "temp-01", "temperature", actor="ops")
    assert assigned["sensor_code"] == "TEMP-01"
    again = calibremind.assign_sensor(cconn, "TEMP-01", "TEMPERATURE")
    assert again["changed"] == []
    with pytest.raises(ConflictError, match="still has 1 assigned"):
        calibremind.delete_rule(cconn, "TEMPERATURE")
    moved = calibremind.assign_sensor(cconn, "TEMP-01", "HUMIDITY")
    assert moved["sensor_type"] == "HUMIDITY"
    assert calibremind.delete_rule(cconn, "TEMPERATURE")["deleted"] is True
    assert calibremind.unassign_sensor(cconn, "TEMP-01")["deleted"] is True
    with pytest.raises(NotFoundError):
        calibremind.unassign_sensor(cconn, "TEMP-01")


def test_due_list_windows_overdue_and_never(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180, warn_before_days=30)
    calibremind.create_rule(cconn, "HUMIDITY", 90, warn_before_days=14, enabled=False)
    # Calibrated 2026-07-15: rule due 2027-01-11, inside the 30-day window.
    _sensor(cconn, "TEMP-01", last="2026-07-15T00:00:00Z")
    # Calibrated long ago: overdue.
    _sensor(cconn, "TEMP-02", last="2026-01-01T00:00:00Z")
    # Fresh: due far beyond the window, not listed.
    _sensor(cconn, "TEMP-03", last="2026-12-20T00:00:00Z")
    # Never calibrated: due now.
    _sensor(cconn, "TEMP-04")
    # Disabled rule reminds nobody.
    _sensor(cconn, "HUM-01", last="2026-01-01T00:00:00Z")
    for code in ("TEMP-01", "TEMP-02", "TEMP-03", "TEMP-04"):
        calibremind.assign_sensor(cconn, code, "TEMPERATURE")
    calibremind.assign_sensor(cconn, "HUM-01", "HUMIDITY")

    due = calibremind.due_list(cconn, at=AT)
    assert [entry["sensor_code"] for entry in due] == ["TEMP-04", "TEMP-02", "TEMP-01"]
    assert due[0]["never_calibrated"] is True
    assert due[0]["overdue"] is True
    assert due[0]["days_until_due"] is None
    assert due[1]["overdue"] is True
    assert due[2]["overdue"] is False
    assert due[2]["due_at"] == "2027-01-11T00:00:00Z"
    assert due[2]["days_until_due"] == 14
    # A zero horizon lists only what is already due.
    assert [e["sensor_code"] for e in calibremind.due_list(cconn, at=AT, horizon_days=0)] == [
        "TEMP-04",
        "TEMP-02",
    ]


def test_due_list_sensor_due_wins_and_retired_skipped(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 365, warn_before_days=30)
    # Rule due is far away, but the sensor's own due date is near.
    _sensor(cconn, "TEMP-01", last="2026-12-01T00:00:00Z", due="2027-01-05T00:00:00Z")
    _sensor(cconn, "TEMP-02", last="2026-01-01T00:00:00Z")
    calibremind.assign_sensor(cconn, "TEMP-01", "TEMPERATURE")
    calibremind.assign_sensor(cconn, "TEMP-02", "TEMPERATURE")
    chambers.set_sensor_status(cconn, "TEMP-02", status="retired")
    due = calibremind.due_list(cconn, at=AT)
    assert [entry["sensor_code"] for entry in due] == ["TEMP-01"]
    assert due[0]["due_at"] == "2027-01-05T00:00:00Z"
    assert due[0]["rule_due_at"] == "2027-12-01T00:00:00Z"


def test_list_filters_and_corrupt_rows_fail_closed(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180)
    calibremind.create_rule(cconn, "HUMIDITY", 90, enabled=False)
    assert [r["sensor_type"] for r in calibremind.list_rules(cconn)] == ["HUMIDITY", "TEMPERATURE"]
    assert [r["sensor_type"] for r in calibremind.list_rules(cconn, enabled=True)] == [
        "TEMPERATURE"
    ]
    cconn.execute(
        "UPDATE calibration_reminder_rules SET note = '  padded  ' WHERE sensor_type = 'HUMIDITY'"
    )
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.list_rules(cconn)
