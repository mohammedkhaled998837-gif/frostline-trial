"""Service tests for site time zones and opening hours."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest

from frostline import sitehours, sites
from frostline.errors import DatabaseError, NotFoundError, ValidationError
from frostline.sitehours_schema import apply_sitehours_schema

UTC = timezone.utc


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sitehours_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="Africa/Cairo")
    sites.create_site(conn, code="SOUTH", name="South cold store", timezone="Europe/Berlin")
    yield conn


def _north_week(conn: sqlite3.Connection) -> None:
    sitehours.set_timezone(conn, "NORTH", actor="ops")
    for day in ("monday", "tuesday", "wednesday", "thursday"):
        sitehours.set_day(conn, "NORTH", day, "08:00", "17:00", actor="ops")
    sitehours.set_day(conn, "NORTH", "friday", "22:00", "06:00", actor="ops")


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS site_opening_hours")
    conn.execute("DROP TABLE IF EXISTS site_hours_profiles")
    conn.commit()
    with pytest.raises(DatabaseError, match="site hours tables are missing"):
        sitehours.set_timezone(conn, "NORTH", "UTC")
    apply_sitehours_schema(conn)
    apply_sitehours_schema(conn)  # second apply is a no-op
    sites.create_site(conn, code="NORTH", name="North cold store")
    assert sitehours.set_timezone(conn, "NORTH", "UTC")["timezone"] == "UTC"


def test_partial_schema_is_refused(conn: sqlite3.Connection) -> None:
    apply_sitehours_schema(conn)
    conn.execute("DROP TABLE site_opening_hours")
    conn.commit()
    with pytest.raises(DatabaseError, match="partially present"):
        apply_sitehours_schema(conn)


def test_profile_defaults_to_register_zone_and_audits(sconn: sqlite3.Connection) -> None:
    created = sitehours.set_timezone(sconn, " north ", note="  Gate hours  ", actor="ops")
    assert created["site_code"] == "NORTH"
    assert created["timezone"] == "Africa/Cairo"
    assert created["note"] == "Gate hours"
    assert created["changed"] == ["timezone"]
    assert created["open_days"] == 0
    assert [day["closed"] for day in created["days"]] == [True] * 7
    again = sitehours.set_timezone(sconn, "NORTH", "Africa/Cairo", note="Gate hours")
    assert again["changed"] == []
    moved = sitehours.set_timezone(sconn, "NORTH", "Europe/Berlin")
    assert moved["changed"] == ["timezone"]
    assert moved["timezone"] == "Europe/Berlin"
    audit = sconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'site_hours'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("site_hours.timezone_set", "NORTH"),
        ("site_hours.timezone_set", "NORTH"),
    ]


def test_timezone_validation(sconn: sqlite3.Connection) -> None:
    for bad in ("Cairo", "GMT+2", "", "Europe/Berlin\u202e", 2, None):
        if bad is None:
            continue  # None means "default", judged elsewhere
        with pytest.raises(ValidationError, match="timezone"):
            sitehours.set_timezone(sconn, "NORTH", bad)  # type: ignore[arg-type]
    assert sitehours.set_timezone(sconn, "NORTH", "UTC")["timezone"] == "UTC"
    with pytest.raises(NotFoundError, match="site"):
        sitehours.set_timezone(sconn, "EAST", "UTC")
    with pytest.raises(ValidationError, match="note"):
        sitehours.set_timezone(sconn, "SOUTH", "UTC", note="x" * 501)
    with pytest.raises(ValidationError, match="control characters"):
        sitehours.set_timezone(sconn, "SOUTH", "UTC", actor="bad\u200bactor")
    assert sitehours.list_profiles(sconn)[0]["site_code"] == "NORTH"


def test_set_day_requires_profile_and_canonicalises(sconn: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError, match="site hours profile"):
        sitehours.set_day(sconn, "NORTH", "monday", "08:00", "17:00")
    sitehours.set_timezone(sconn, "NORTH")
    monday = sitehours.set_day(sconn, "NORTH", "Mon", "8:00", "17:00", actor="ops")
    assert monday["day"] == "monday"
    assert monday["opens_at"] == "08:00"
    assert monday["overnight"] is False
    assert monday["changed"] == ["opens_at", "closes_at"]
    same = sitehours.set_day(sconn, "NORTH", 0, "08:00", "17:00")
    assert same["changed"] == []
    night = sitehours.set_day(sconn, "NORTH", "4", "22:00", "6:00")
    assert night["day"] == "friday"
    assert night["closes_at"] == "06:00"
    assert night["overnight"] is True
    full = sitehours.set_day(sconn, "NORTH", "saturday", "00:00", "24:00")
    assert full["overnight"] is False
    shown = sitehours.get_hours(sconn, "north")
    assert shown["open_days"] == 3
    assert [day["day"] for day in shown["days"] if not day["closed"]] == [
        "monday",
        "friday",
        "saturday",
    ]
    sunday = shown["days"][6]
    assert sunday["closed"] is True
    assert sunday["opens_at"] is None


def test_weekday_and_time_validation(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH")
    for bad_day in ("funday", "mo", "", 7, -1, True, 1.5, None):
        with pytest.raises(ValidationError, match="weekday"):
            sitehours.set_day(sconn, "NORTH", bad_day, "08:00", "17:00")  # type: ignore[arg-type]
    for opens, closes in (
        ("24:00", "17:00"),
        ("08:00", "24:01"),
        ("08:60", "17:00"),
        ("08:00:00", "17:00"),
        ("\u0668:\u0660\u0660", "17:00"),
        ("08:00", "08:00"),
        ("", "17:00"),
        (8, "17:00"),
    ):
        with pytest.raises(ValidationError, match=r"opens at|closes at|empty"):
            sitehours.set_day(sconn, "NORTH", "monday", opens, closes)  # type: ignore[arg-type]
    assert sitehours.get_hours(sconn, "NORTH")["open_days"] == 0


def test_close_day_and_delete_profile(sconn: sqlite3.Connection) -> None:
    _north_week(sconn)
    closed = sitehours.close_day(sconn, "NORTH", "friday", actor="ops")
    assert closed["closed"] is True
    assert closed["changed"] == ["opens_at", "closes_at"]
    again = sitehours.close_day(sconn, "NORTH", "friday")
    assert again["changed"] == []
    assert sitehours.get_hours(sconn, "NORTH")["open_days"] == 4
    deleted = sitehours.delete_profile(sconn, "NORTH", actor="ops")
    assert deleted == {
        "deleted": True,
        "site_code": "NORTH",
        "timezone": "Africa/Cairo",
        "open_days": 4,
    }
    with pytest.raises(NotFoundError, match="site hours profile"):
        sitehours.get_hours(sconn, "NORTH")
    assert sconn.execute("SELECT COUNT(*) FROM site_opening_hours").fetchone()[0] == 0
    actions = [
        entry["action"]
        for entry in sconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'site_hours' ORDER BY id"
        )
    ]
    assert actions[-2:] == ["site_hours.day_closed", "site_hours.profile_deleted"]


def test_check_open_in_site_zone(sconn: sqlite3.Connection) -> None:
    _north_week(sconn)
    # Monday 2026-12-28 08:00 in Cairo (UTC+2 in December) is 06:00Z.
    opening = sitehours.check_open(sconn, "NORTH", "2026-12-28T06:00:00Z")
    assert opening["open"] is True
    assert opening["local_time"] == "2026-12-28T08:00:00+02:00"
    assert opening["weekday"] == "monday"
    assert opening["window"]["day"] == "monday"
    assert opening["next_change_utc"] == "2026-12-28T15:00:00Z"
    assert opening["next_change_to"] == "closed"
    before = sitehours.check_open(sconn, "NORTH", "2026-12-28T05:59:00Z")
    assert before["open"] is False
    assert before["window"] is None
    assert before["next_change_utc"] == "2026-12-28T06:00:00Z"
    assert before["next_change_local"] == "2026-12-28T08:00:00+02:00"
    assert before["next_change_to"] == "open"
    closing = sitehours.check_open(sconn, "NORTH", "2026-12-28T15:00:00Z")
    assert closing["open"] is False  # half-open: closed at the closing minute
    assert closing["next_change_utc"] == "2026-12-29T06:00:00Z"
    offset = sitehours.check_open(sconn, "NORTH", "2026-12-28T10:00:00+02:00")
    assert offset["open"] is True
    assert offset["instant_utc"] == "2026-12-28T08:00:00Z"


def test_check_overnight_spill_and_weekend(sconn: sqlite3.Connection) -> None:
    _north_week(sconn)
    # Friday 22:00-06:00 Cairo: Saturday 03:00 local is 01:00Z.
    small_hours = sitehours.check_open(sconn, "NORTH", "2027-01-02T01:00:00Z")
    assert small_hours["open"] is True
    assert small_hours["weekday"] == "saturday"
    assert small_hours["window"]["day"] == "friday"
    assert small_hours["next_change_utc"] == "2027-01-02T04:00:00Z"
    after = sitehours.check_open(sconn, "NORTH", "2027-01-02T04:00:00Z")
    assert after["open"] is False
    assert after["next_change_utc"] == "2027-01-04T06:00:00Z"  # Monday 08:00 local
    friday_evening = sitehours.check_open(sconn, "NORTH", "2027-01-01T19:59:00Z")
    assert friday_evening["open"] is False
    assert friday_evening["next_change_utc"] == "2027-01-01T20:00:00Z"


def test_check_daylight_saving(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "SOUTH")  # Europe/Berlin from the register
    for day in ("monday", "tuesday", "wednesday", "thursday", "friday"):
        sitehours.set_day(sconn, "SOUTH", day, "08:00", "17:00")
    # Friday 2026-03-27 is CET (UTC+1); clocks jump that weekend, so
    # Monday 2026-03-30 opens at 06:00Z instead of 07:00Z.
    friday_close = sitehours.check_open(sconn, "SOUTH", "2026-03-27T16:00:00Z")
    assert friday_close["open"] is False
    assert friday_close["next_change_utc"] == "2026-03-30T06:00:00Z"
    monday = sitehours.check_open(sconn, "SOUTH", "2026-03-30T06:30:00Z")
    assert monday["open"] is True
    assert monday["local_time"] == "2026-03-30T08:30:00+02:00"
    assert monday["next_change_utc"] == "2026-03-30T15:00:00Z"


def test_check_never_flips_and_instant_forms(sconn: sqlite3.Connection) -> None:
    sitehours.set_timezone(sconn, "NORTH", "UTC")
    closed = sitehours.check_open(sconn, "NORTH", "2026-12-28T10:00:00Z")
    assert closed["open"] is False
    assert closed["next_change_utc"] is None
    assert closed["next_change_to"] is None
    for day in range(7):
        sitehours.set_day(sconn, "NORTH", day, "00:00", "24:00")
    always = sitehours.check_open(sconn, "NORTH", datetime(2026, 12, 28, 10, tzinfo=UTC))
    assert always["open"] is True
    assert always["next_change_utc"] is None
    with pytest.raises(ValidationError, match="naive"):
        sitehours.check_open(sconn, "NORTH", datetime(2026, 12, 28, 10))
    for bad in ("next monday", "", 20261228):
        with pytest.raises(ValidationError, match="instant"):
            sitehours.check_open(sconn, "NORTH", bad)  # type: ignore[arg-type]
    bare_date = sitehours.check_open(sconn, "NORTH", "2026-12-28")
    assert bare_date["instant_utc"] == "2026-12-28T00:00:00Z"


def test_list_profiles_pagination(sconn: sqlite3.Connection) -> None:
    _north_week(sconn)
    sitehours.set_timezone(sconn, "SOUTH")
    listed = sitehours.list_profiles(sconn)
    assert [(entry["site_code"], entry["open_days"]) for entry in listed] == [
        ("NORTH", 5),
        ("SOUTH", 0),
    ]
    assert [entry["site_code"] for entry in sitehours.list_profiles(sconn, limit=1, offset=1)] == [
        "SOUTH"
    ]
    with pytest.raises(ValidationError, match="limit"):
        sitehours.list_profiles(sconn, limit=0)


def test_corrupt_rows_fail_closed(sconn: sqlite3.Connection) -> None:
    _north_week(sconn)
    sconn.execute("UPDATE site_hours_profiles SET timezone = 'Nowhere/Special'")
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")
    sconn.execute("UPDATE site_hours_profiles SET timezone = 'Africa/Cairo'")
    sconn.execute("UPDATE site_opening_hours SET opens_at = '8:00' WHERE weekday = 0")
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.check_open(sconn, "NORTH", "2026-12-28T06:00:00Z")
    sconn.execute("UPDATE site_opening_hours SET opens_at = '08:00' WHERE weekday = 0")
    sconn.execute("UPDATE site_hours_profiles SET updated_at = '2020-01-01T00:00:00Z'")
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.list_profiles(sconn)
