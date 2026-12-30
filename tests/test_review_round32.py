"""Adversarial review round 32: calibration reminder rules."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import calibremind, chambers
from frostline.calibremind_schema import apply_calibremind_schema
from frostline.errors import DatabaseError, ValidationError

AT = "2026-12-28T00:00:00Z"
STAMP = "2026-12-20T00:00:00Z"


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


def _insert_assignment(conn: sqlite3.Connection, code: str, sensor_type: str) -> None:
    conn.execute(
        "INSERT INTO calibration_reminder_assignments (sensor_code, sensor_type, "
        "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, 'ops', ?, 'ops')",
        (code, sensor_type, STAMP, STAMP),
    )
    conn.commit()


def test_calendar_edges_are_typed_not_raw(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 3650, warn_before_days=30)
    _sensor(cconn, "TEMP-01", last="9999-06-01T00:00:00Z")
    calibremind.assign_sensor(cconn, "TEMP-01", "TEMPERATURE")
    # Last calibration plus the interval falls past the calendar.
    with pytest.raises(ValidationError, match="calendar"):
        calibremind.due_list(cconn, at=AT)
    # The warning horizon itself falls past the calendar.
    cconn.execute(
        "UPDATE sensors SET last_calibrated_at = '2026-12-01T00:00:00Z' WHERE code = 'TEMP-01'"
    )
    cconn.commit()
    with pytest.raises(ValidationError, match="calendar"):
        calibremind.due_list(cconn, at="9999-12-31T23:59:00Z")


def test_stored_stamps_past_calendar_are_incoherent(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180)
    _sensor(cconn, "TEMP-01", last="2026-12-01T00:00:00Z")
    calibremind.assign_sensor(cconn, "TEMP-01", "TEMPERATURE")
    # An offset stamp whose UTC form falls past the calendar.
    cconn.execute("UPDATE calibration_reminder_rules SET created_at = '9999-12-31T23:00:00-02:00'")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.list_rules(cconn)
    cconn.execute("UPDATE calibration_reminder_rules SET created_at = updated_at")
    cconn.execute(
        "UPDATE sensors SET last_calibrated_at = '9999-12-31T23:00:00-02:00' WHERE code = 'TEMP-01'"
    )
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.due_list(cconn, at=AT)


def test_orphan_assignments_refused_but_unassign_repairs(
    cconn: sqlite3.Connection,
) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180)
    _sensor(cconn, "TEMP-01")
    # Hand-restored assignment for a sensor the register does not hold.
    _insert_assignment(cconn, "GHOST-01", "TEMPERATURE")
    with pytest.raises(DatabaseError, match="GHOST-01"):
        calibremind.list_assignments(cconn)
    with pytest.raises(DatabaseError, match="GHOST-01"):
        calibremind.due_list(cconn, at=AT)
    # The repair path stays open.
    assert calibremind.unassign_sensor(cconn, "GHOST-01")["deleted"] is True
    # An assignment naming a rule that does not exist is likewise refused.
    _insert_assignment(cconn, "TEMP-01", "PRESSURE")
    with pytest.raises(DatabaseError, match="PRESSURE"):
        calibremind.list_assignments(cconn)
    assert calibremind.unassign_sensor(cconn, "TEMP-01")["deleted"] is True


def test_corrupt_sensor_row_fails_closed_in_due_list(
    cconn: sqlite3.Connection,
) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 180)
    _sensor(cconn, "TEMP-01", last="2026-01-01T00:00:00Z")
    calibremind.assign_sensor(cconn, "TEMP-01", "TEMPERATURE")
    # A due moment at or before the last calibration is incoherent.
    cconn.execute(
        "UPDATE sensors SET calibration_due_at = '2026-01-01T00:00:00Z' WHERE code = 'TEMP-01'"
    )
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.due_list(cconn, at=AT)
    cconn.execute("UPDATE sensors SET calibration_due_at = '' WHERE code = 'TEMP-01'")
    # A non-text calibration stamp is incoherent, not a raw parse error.
    cconn.execute("UPDATE sensors SET last_calibrated_at = X'32303236' WHERE code = 'TEMP-01'")
    cconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.due_list(cconn, at=AT)
    cconn.execute(
        "UPDATE sensors SET last_calibrated_at = '2026-01-01T00:00:00Z', "
        "code = 'temp-01' WHERE code = 'TEMP-01'"
    )
    cconn.commit()
    # A non-canonical sensor code is not the assigned sensor.
    with pytest.raises(DatabaseError, match="incoherent"):
        calibremind.due_list(cconn, at=AT)


def test_due_order_is_by_moment_not_calendar_day(cconn: sqlite3.Connection) -> None:
    calibremind.create_rule(cconn, "TEMPERATURE", 365, warn_before_days=30)
    # Same calendar day: AAA-01 is due later today, ZZZ-01 already overdue.
    _sensor(cconn, "AAA-01", last="2026-01-01T00:00:00Z", due="2026-12-28T23:00:00Z")
    _sensor(cconn, "ZZZ-01", last="2026-01-01T00:00:00Z", due="2026-12-28T00:00:00Z")
    calibremind.assign_sensor(cconn, "AAA-01", "TEMPERATURE")
    calibremind.assign_sensor(cconn, "ZZZ-01", "TEMPERATURE")
    due = calibremind.due_list(cconn, at="2026-12-28T12:00:00Z")
    assert [entry["sensor_code"] for entry in due] == ["ZZZ-01", "AAA-01"]
    assert due[0]["overdue"] is True
    # A one-row page must still surface the overdue sensor (CLI exit 1).
    page = calibremind.due_list(cconn, at="2026-12-28T12:00:00Z", limit=1)
    assert [entry["sensor_code"] for entry in page] == ["ZZZ-01"]
