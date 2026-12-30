"""Shared builders for the chamber/sensor/excursion service tests."""

from __future__ import annotations

import sqlite3

from frostline import chambers, chambers_monitoring

T0 = "2026-12-20T00:00:00Z"


def make_chamber(conn: sqlite3.Connection, code: str = "FZ-01") -> dict:
    # The fixture operator states grading thresholds explicitly;
    # they are this site's policy in the tests, not a built-in.
    return chambers.create_chamber(
        conn,
        code=code,
        name="Freezer 1",
        kind="freezer",
        temp_min_milli=-25_000,
        temp_max_milli=-18_000,
        target_milli=-21_000,
        severity_minor_limit_milli=2_000,
        severity_major_limit_milli=5_000,
        severity_sustained_minutes=240,
        actor="sam",
    )


def make_sensor(conn: sqlite3.Connection, code: str = "FZ-01-S1") -> dict:
    return chambers.add_sensor(conn, chamber_code="FZ-01", code=code, actor="sam")


def read(
    conn: sqlite3.Connection,
    temp_milli: int,
    at: str,
    sensor: str = "FZ-01-S1",
) -> dict:
    return chambers_monitoring.record_reading(
        conn, sensor_code=sensor, temp_milli=temp_milli, recorded_at=at, actor="sam"
    )
