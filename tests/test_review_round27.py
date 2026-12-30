"""Adversarial review of site time zones and opening hours (round 27)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo

import pytest

from frostline import sitehours, sites
from frostline.errors import DatabaseError, ValidationError
from frostline.sitehours_schema import apply_sitehours_schema

STAMP = "2026-12-26T00:00:00Z"


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sitehours_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Africa/Cairo")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Europe/Berlin")
    yield conn


def _insert_profile(conn: sqlite3.Connection, site_code: str, timezone: str = "UTC") -> None:
    conn.execute(
        "INSERT INTO site_hours_profiles (site_code, timezone, note, created_at, "
        "created_by, updated_at, updated_by) VALUES (?, ?, '', ?, 'ops', ?, 'ops')",
        (site_code, timezone, STAMP, STAMP),
    )
    conn.commit()


def _insert_window(conn: sqlite3.Connection, site_code: str, weekday: int) -> None:
    conn.execute(
        "INSERT INTO site_opening_hours (site_code, weekday, opens_at, closes_at, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (?, ?, '08:00', '17:00', ?, 'ops', ?, 'ops')",
        (site_code, weekday, STAMP, STAMP),
    )
    conn.commit()


def test_lookalike_actor_refused(sconn: sqlite3.Connection) -> None:
    # The Kelvin sign folds to "k": it must not shadow the ASCII actor.
    with pytest.raises(ValidationError, match="lookalike"):
        sitehours.set_timezone(sconn, "NORTH", "UTC", actor="\u212aevin")
    assert sconn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 0
    created = sitehours.set_timezone(sconn, "NORTH", "UTC", actor="خالد")
    assert created["created_by"] == "خالد"
    # Even a no-op update judges the actor before reporting no change.
    with pytest.raises(ValidationError, match="lookalike"):
        sitehours.set_timezone(sconn, "NORTH", "UTC", actor="\u212aevin")


def test_corrupt_actor_rows_fail_closed(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    sitehours.set_day(sconn, "NORTH", "monday", "08:00", "17:00", actor="ops")
    for column, value in (
        ("created_by", ""),
        ("updated_by", " ops "),
        ("created_by", "\u212aevin"),
        ("updated_by", "x" * 81),
    ):
        sconn.execute(f"UPDATE site_hours_profiles SET {column} = ?", (value,))
        sconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            sitehours.get_hours(sconn, "NORTH")
        sconn.execute("UPDATE site_hours_profiles SET created_by = 'ops', updated_by = 'ops'")
        sconn.commit()
    sconn.execute("UPDATE site_opening_hours SET created_by = ''")
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.check_open(sconn, "NORTH", "2026-12-28T10:00:00Z")


def test_duplicate_profile_twin_not_ignored(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    _insert_profile(sconn, "north", "Europe/Berlin")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.check_open(sconn, "NORTH", "2026-12-28T10:00:00Z")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.delete_profile(sconn, "NORTH", actor="ops")
    assert sconn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 2


def test_lowercase_twin_blocks_creation(sconn: sqlite3.Connection) -> None:
    _insert_profile(sconn, "north")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    rows = sconn.execute("SELECT site_code FROM site_hours_profiles").fetchall()
    assert [row["site_code"] for row in rows] == ["north"]


def test_lowercase_window_twin_fails_closed(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    sitehours.set_day(sconn, "NORTH", "monday", "08:00", "17:00", actor="ops")
    _insert_window(sconn, "north", 1)
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.set_day(sconn, "NORTH", "tuesday", "08:00", "17:00", actor="ops")
    rows = sconn.execute("SELECT site_code, weekday FROM site_opening_hours").fetchall()
    assert [(row["site_code"], row["weekday"]) for row in rows] == [("NORTH", 0), ("north", 1)]


def test_orphan_windows_not_silently_adopted(sconn: sqlite3.Connection) -> None:
    _insert_window(sconn, "NORTH", 0)
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    assert sconn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 0


def test_host_dependent_timezones_refused(sconn: sqlite3.Connection) -> None:
    # These name the host machine's own zone, so the same profile would
    # mean different hours on a different machine.
    for zone in ("localtime", "Factory", "posixrules"):
        with pytest.raises(ValidationError, match="timezone"):
            sitehours.set_timezone(sconn, "NORTH", zone)
    assert sconn.execute("SELECT COUNT(*) FROM site_hours_profiles").fetchone()[0] == 0
    _insert_profile(sconn, "NORTH", "localtime")
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")


def test_calendar_edge_instants_are_typed(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    sitehours.set_day(sconn, "NORTH", "friday", "00:00", "24:00", actor="ops")
    # 9999-12-31 is a Friday; the next flip is beyond the calendar.
    edge = sitehours.check_open(sconn, "NORTH", "9999-12-31T23:59:00Z")
    assert edge["open"] is True
    assert edge["next_change_utc"] is None
    with pytest.raises(ValidationError, match="instant"):
        sitehours.check_open(sconn, "NORTH", "9999-12-31T23:00:00-02:00")
    sitehours.set_timezone(sconn, "SOUTH", "America/New_York", actor="ops")
    with pytest.raises(ValidationError, match="instant"):
        sitehours.check_open(sconn, "SOUTH", "0001-01-01T00:00:00Z")


def test_naive_offset_datetime_refused(sconn: sqlite3.Connection) -> None:
    class NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

        def tzname(self, dt: datetime | None) -> str | None:
            return None

        def dst(self, dt: datetime | None) -> timedelta | None:
            return None

    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    with pytest.raises(ValidationError, match="timezone"):
        sitehours.check_open(sconn, "NORTH", datetime(2026, 12, 28, 10, tzinfo=NoOffset()))


def test_fall_back_ambiguous_window_guard(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "SOUTH", actor="ops")  # Europe/Berlin
    sitehours.set_day(sconn, "SOUTH", "sunday", "02:00", "03:00", actor="ops")
    # 2026-10-25: 02:30 happens twice in Berlin (CEST then CET).
    first = sitehours.check_open(sconn, "SOUTH", "2026-10-25T00:30:00Z")
    second = sitehours.check_open(sconn, "SOUTH", "2026-10-25T01:30:00Z")
    assert first["open"] is True
    assert second["open"] is True
    assert first["next_change_utc"] == "2026-10-25T02:00:00Z"


def test_overnight_overlap_guard(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC", actor="ops")
    sitehours.set_day(sconn, "NORTH", "monday", "22:00", "06:00", actor="ops")
    sitehours.set_day(sconn, "NORTH", "tuesday", "04:00", "17:00", actor="ops")
    # Tuesday 05:00 is covered by both windows; the day's own wins and
    # the site stays open until Tuesday's close.
    result = sitehours.check_open(sconn, "NORTH", "2026-12-29T05:00:00Z")
    assert result["open"] is True
    assert result["window"]["day"] == "tuesday"
    assert result["next_change_utc"] == "2026-12-29T17:00:00Z"
