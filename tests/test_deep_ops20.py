"""Deep boundary tests for site time zones and opening hours."""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from frostline import sitehours, sites
from frostline.errors import DatabaseError, ValidationError
from frostline.sitehours_schema import apply_sitehours_schema
from frostline.timeutil import parse_ts

UTC = timezone.utc


@pytest.fixture()
def sconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_sitehours_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store", timezone="UTC")
    yield conn


def _profile(
    conn: sqlite3.Connection, zone: str = "UTC", days: dict[int, tuple[str, str]] | None = None
) -> None:
    sitehours.set_timezone(conn, "NORTH", zone, actor="ops")
    for weekday, (opens, closes) in (days or {}).items():
        sitehours.set_day(conn, "NORTH", weekday, opens, closes, actor="ops")


# --- weekday and wall-clock parsing boundaries --------------------------


@pytest.mark.parametrize(
    ("value", "weekday"),
    [
        (0, 0),
        (6, 6),
        ("0", 0),
        ("6", 6),
        ("monday", 0),
        ("SUNDAY", 6),
        (" Wed ", 2),
        ("thu", 3),
        ("tue", 1),
    ],
)
def test_weekday_spellings(value: str | int, weekday: int) -> None:
    assert sitehours.parse_weekday(value) == weekday


@pytest.mark.parametrize(
    "value", ["07", "+1", "1.0", "mon.", "tues", "\u0661", "monday\nx", 7, -1, True, 2.0]
)
def test_weekday_refusals(value: object) -> None:
    with pytest.raises(ValidationError, match="weekday"):
        sitehours.parse_weekday(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "canonical"),
    [("0:00", "00:00"), ("23:59", "23:59"), (" 8:05 ", "08:05"), ("00:01", "00:01")],
)
def test_time_spellings_canonicalise(value: str, canonical: str) -> None:
    assert sitehours.parse_time(value, field="opens at") == canonical


@pytest.mark.parametrize(
    "value", ["24:00", "23:60", "8:5", "8:005", "+8:00", "8.00", "8:00am", "\u0668:00"]
)
def test_time_refusals_as_open(value: str) -> None:
    with pytest.raises(ValidationError, match="opens at"):
        sitehours.parse_time(value, field="opens at")


def test_midnight_end_only_as_close(sconn: sqlite3.Connection) -> None:
    assert sitehours.parse_time("24:00", field="closes at", allow_midnight_end=True) == "24:00"
    _profile(sconn)
    with pytest.raises(ValidationError, match="closes at"):
        sitehours.set_day(sconn, "NORTH", 0, "08:00", "24:00:00")


# --- one-minute and midnight windows -------------------------------------


def test_one_minute_overnight_window(sconn: sqlite3.Connection) -> None:
    # Monday 2026-12-28 23:59-00:00: open for exactly one minute.
    _profile(sconn, days={0: ("23:59", "00:00")})
    shown = sitehours.get_hours(sconn, "NORTH")["days"][0]
    assert shown["overnight"] is True
    before = sitehours.check_open(sconn, "NORTH", "2026-12-28T23:58:00Z")
    assert before["open"] is False
    assert before["next_change_utc"] == "2026-12-28T23:59:00Z"
    inside = sitehours.check_open(sconn, "NORTH", "2026-12-28T23:59:30Z")
    assert inside["open"] is True
    assert inside["next_change_utc"] == "2026-12-29T00:00:00Z"
    assert inside["next_change_to"] == "closed"
    after = sitehours.check_open(sconn, "NORTH", "2026-12-29T00:00:00Z")
    assert after["open"] is False
    # The next opening is a week later, inside the eight-day scan.
    assert after["next_change_utc"] == "2027-01-04T23:59:00Z"


def test_one_minute_after_midnight_window(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={1: ("00:00", "00:01")})  # Tuesday only
    inside = sitehours.check_open(sconn, "NORTH", "2026-12-29T00:00:59Z")
    assert inside["open"] is True
    assert inside["next_change_utc"] == "2026-12-29T00:01:00Z"
    after = sitehours.check_open(sconn, "NORTH", "2026-12-29T00:01:00Z")
    assert after["open"] is False
    assert after["next_change_utc"] == "2027-01-05T00:00:00Z"


def test_close_at_2400_is_not_overnight(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("23:00", "24:00")})
    assert sitehours.get_hours(sconn, "NORTH")["days"][0]["overnight"] is False
    inside = sitehours.check_open(sconn, "NORTH", "2026-12-28T23:59:00Z")
    assert inside["open"] is True
    assert inside["next_change_utc"] == "2026-12-29T00:00:00Z"


def test_seconds_do_not_move_the_flip(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("08:00", "17:00")})
    almost = sitehours.check_open(sconn, "NORTH", "2026-12-28T07:59:59Z")
    assert almost["open"] is False
    assert almost["next_change_utc"] == "2026-12-28T08:00:00Z"
    last_second = sitehours.check_open(sconn, "NORTH", "2026-12-28T16:59:59.999999Z")
    assert last_second["open"] is True
    assert last_second["next_change_utc"] == "2026-12-28T17:00:00Z"


# --- continuity across windows -------------------------------------------


def test_overnight_spill_meets_morning_window(sconn: sqlite3.Connection) -> None:
    # Friday night shift runs into a Saturday day window with no gap:
    # the flip is Saturday's close, not the 06:00 seam.
    _profile(sconn, days={4: ("22:00", "06:00"), 5: ("06:00", "12:00")})
    small_hours = sitehours.check_open(sconn, "NORTH", "2027-01-02T05:59:00Z")
    assert small_hours["open"] is True
    assert small_hours["window"]["day"] == "friday"
    assert small_hours["next_change_utc"] == "2027-01-02T12:00:00Z"
    seam = sitehours.check_open(sconn, "NORTH", "2027-01-02T06:00:00Z")
    assert seam["open"] is True
    assert seam["window"]["day"] == "saturday"
    assert seam["next_change_utc"] == "2027-01-02T12:00:00Z"


def test_day_window_meets_overnight_window(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("08:00", "22:00"), 1: ("22:00", "06:00")})
    # Monday closes at 22:00 and nothing opens until Tuesday 22:00.
    monday = sitehours.check_open(sconn, "NORTH", "2026-12-28T21:00:00Z")
    assert monday["next_change_utc"] == "2026-12-28T22:00:00Z"
    tuesday = sitehours.check_open(sconn, "NORTH", "2026-12-29T23:00:00Z")
    assert tuesday["open"] is True
    assert tuesday["next_change_utc"] == "2026-12-30T06:00:00Z"


def test_sunday_overnight_wraps_into_monday(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={6: ("22:00", "06:00")})
    monday = sitehours.check_open(sconn, "NORTH", "2026-12-28T03:00:00Z")
    assert monday["open"] is True
    assert monday["weekday"] == "monday"
    assert monday["window"]["day"] == "sunday"
    assert monday["next_change_utc"] == "2026-12-28T06:00:00Z"
    sunday = sitehours.check_open(sconn, "NORTH", "2027-01-03T21:59:00Z")
    assert sunday["open"] is False
    assert sunday["next_change_utc"] == "2027-01-03T22:00:00Z"


def test_every_night_shift_leaves_daytime_closed(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days=dict.fromkeys(range(7), ("22:00", "06:00")))
    noon = sitehours.check_open(sconn, "NORTH", "2026-12-28T12:00:00Z")
    assert noon["open"] is False
    assert noon["next_change_utc"] == "2026-12-28T22:00:00Z"
    night = sitehours.check_open(sconn, "NORTH", "2026-12-28T23:00:00Z")
    assert night["open"] is True
    assert night["next_change_utc"] == "2026-12-29T06:00:00Z"


# --- daylight saving ------------------------------------------------------


def test_berlin_fall_back_repeated_hour(sconn: sqlite3.Connection) -> None:
    # Sunday 2026-10-25: 02:00-03:00 happens twice in Berlin. A
    # 02:30-04:00 window opens, closes for the repeated half hour,
    # then opens again.
    _profile(sconn, "Europe/Berlin", {6: ("02:30", "04:00")})
    first = sitehours.check_open(sconn, "NORTH", "2026-10-25T00:30:00Z")
    assert first["open"] is True
    assert first["local_time"] == "2026-10-25T02:30:00+02:00"
    assert first["next_change_utc"] == "2026-10-25T01:00:00Z"
    repeated = sitehours.check_open(sconn, "NORTH", "2026-10-25T01:00:00Z")
    assert repeated["open"] is False
    assert repeated["local_time"] == "2026-10-25T02:00:00+01:00"
    assert repeated["next_change_utc"] == "2026-10-25T01:30:00Z"
    second = sitehours.check_open(sconn, "NORTH", "2026-10-25T01:30:00Z")
    assert second["open"] is True
    assert second["local_time"] == "2026-10-25T02:30:00+01:00"
    assert second["next_change_utc"] == "2026-10-25T03:00:00Z"


def test_berlin_spring_forward_gap(sconn: sqlite3.Connection) -> None:
    # Sunday 2026-03-29: 02:30 never happens in Berlin, so a
    # 02:30-05:00 window effectively opens at 03:00 local (01:00Z).
    _profile(sconn, "Europe/Berlin", {6: ("02:30", "05:00")})
    before = sitehours.check_open(sconn, "NORTH", "2026-03-29T00:59:00Z")
    assert before["open"] is False
    assert before["local_time"] == "2026-03-29T01:59:00+01:00"
    assert before["next_change_utc"] == "2026-03-29T01:00:00Z"
    inside = sitehours.check_open(sconn, "NORTH", "2026-03-29T01:00:00Z")
    assert inside["open"] is True
    assert inside["local_time"] == "2026-03-29T03:00:00+02:00"
    assert inside["next_change_utc"] == "2026-03-29T03:00:00Z"


def test_cairo_dst_start_and_end(sconn: sqlite3.Connection) -> None:
    # Egypt springs forward on the last Friday of April and falls
    # back at the end of the last Thursday of October.
    _profile(sconn, "Africa/Cairo", dict.fromkeys(range(5), ("08:00", "17:00")))
    # Friday 2026-04-24 is already UTC+3, so 08:00 local is 05:00Z.
    spring = sitehours.check_open(sconn, "NORTH", "2026-04-24T05:00:00Z")
    assert spring["open"] is True
    assert spring["local_time"] == "2026-04-24T08:00:00+03:00"
    # Thursday 2026-04-23 was still UTC+2.
    before = sitehours.check_open(sconn, "NORTH", "2026-04-23T05:00:00Z")
    assert before["open"] is False
    assert before["next_change_utc"] == "2026-04-23T06:00:00Z"
    # Friday 2026-10-30 is back to UTC+2.
    autumn = sitehours.check_open(sconn, "NORTH", "2026-10-30T05:00:00Z")
    assert autumn["open"] is False
    assert autumn["next_change_utc"] == "2026-10-30T06:00:00Z"


def test_sydney_southern_hemisphere_dst(sconn: sqlite3.Connection) -> None:
    _profile(sconn, "Australia/Sydney", dict.fromkeys(range(5), ("08:00", "17:00")))
    # Monday 2026-01-05 is AEDT (UTC+11): 08:00 local is Sunday 21:00Z.
    summer = sitehours.check_open(sconn, "NORTH", "2026-01-04T21:00:00Z")
    assert summer["open"] is True
    assert summer["weekday"] == "monday"
    assert summer["local_time"] == "2026-01-05T08:00:00+11:00"
    # Monday 2026-07-06 is AEST (UTC+10): 08:00 local is Sunday 22:00Z.
    winter = sitehours.check_open(sconn, "NORTH", "2026-07-05T21:00:00Z")
    assert winter["open"] is False
    assert winter["next_change_utc"] == "2026-07-05T22:00:00Z"


def test_fractional_and_dateline_offsets(sconn: sqlite3.Connection) -> None:
    # Kathmandu is UTC+5:45, so an 08:00 opening flips at 02:15Z.
    _profile(sconn, "Asia/Kathmandu", {0: ("08:00", "17:00")})
    opening = sitehours.check_open(sconn, "NORTH", "2026-12-28T02:15:00Z")
    assert opening["open"] is True
    assert opening["local_time"] == "2026-12-28T08:00:00+05:45"
    assert opening["next_change_utc"] == "2026-12-28T11:15:00Z"
    # Kiritimati is UTC+14: Sunday evening UTC is already Monday there.
    sitehours.set_timezone(sconn, "NORTH", "Pacific/Kiritimati")
    monday = sitehours.check_open(sconn, "NORTH", "2026-12-27T20:00:00Z")
    assert monday["open"] is True
    assert monday["weekday"] == "monday"
    assert monday["local_date"] == "2026-12-28"


# --- profile text and pagination boundaries -------------------------------


def test_note_and_actor_boundaries(sconn: sqlite3.Connection) -> None:
    created = sitehours.set_timezone(sconn, "NORTH", "UTC", note="x" * 500, actor="a" * 80)
    assert created["note"] == "x" * 500
    assert created["created_by"] == "a" * 80
    # A note that only fits after trimming is judged on stored text.
    trimmed = sitehours.set_timezone(sconn, "NORTH", note="  " + "y" * 500 + "  ")
    assert trimmed["note"] == "y" * 500
    # note=None keeps, note="" clears.
    kept = sitehours.set_timezone(sconn, "NORTH", "Europe/Berlin")
    assert kept["note"] == "y" * 500
    cleared = sitehours.set_timezone(sconn, "NORTH", note="")
    assert cleared["note"] == ""
    assert cleared["changed"] == ["note"]
    blank_actor = sitehours.set_timezone(sconn, "NORTH", "UTC", actor="   ")
    assert blank_actor["updated_by"] == "operator"
    with pytest.raises(ValidationError, match="actor"):
        sitehours.set_timezone(sconn, "NORTH", "UTC", actor="a" * 81)


def test_list_profiles_pagination_tiling(sconn: sqlite3.Connection) -> None:
    for index in range(9):
        code = f"SITE{index}"
        sites.create_site(sconn, code=code, name=f"Site {index}", timezone="UTC")
        sitehours.set_timezone(sconn, code, "UTC")
    pages = [
        [entry["site_code"] for entry in sitehours.list_profiles(sconn, limit=4, offset=offset)]
        for offset in (0, 4, 8)
    ]
    assert [code for page in pages for code in page] == [f"SITE{index}" for index in range(9)]
    assert sitehours.list_profiles(sconn, limit=4, offset=9) == []
    with pytest.raises(ValidationError, match="offset"):
        sitehours.list_profiles(sconn, offset=-1)


def test_replace_window_audits_from_and_to(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("22:00", "06:00")})
    replaced = sitehours.set_day(sconn, "NORTH", 0, "08:00", "17:00", actor="ops")
    assert replaced["overnight"] is False
    assert replaced["changed"] == ["opens_at", "closes_at"]
    detail = sconn.execute(
        "SELECT detail FROM audit_log WHERE action = 'site_hours.day_set' ORDER BY id DESC"
    ).fetchone()[0]
    assert json.loads(detail)["from"] == {"opens_at": "22:00", "closes_at": "06:00"}
    sitehours.close_day(sconn, "NORTH", 0)
    reopened = sitehours.set_day(sconn, "NORTH", 0, "09:00", "18:00")
    assert reopened["opens_at"] == "09:00"
    assert sitehours.get_hours(sconn, "NORTH")["open_days"] == 1


# --- corrupt rows and calendar edges --------------------------------------


@pytest.mark.parametrize(
    "update",
    [
        "UPDATE site_hours_profiles SET created_by = ''",
        "UPDATE site_hours_profiles SET created_by = ' ops '",
        "UPDATE site_hours_profiles SET updated_by = '" + "x" * 81 + "'",
        "UPDATE site_opening_hours SET created_by = ''",
        "UPDATE site_opening_hours SET updated_by = ' ops '",
    ],
)
def test_corrupt_actor_rows_fail_closed(sconn: sqlite3.Connection, update: str) -> None:
    _profile(sconn, days={0: ("08:00", "17:00")})
    sconn.execute(update)
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")


def test_lower_case_twin_rows_fail_closed(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("08:00", "17:00")})
    stamp = "'2026-01-01T00:00:00Z', 'ops', '2026-01-01T00:00:00Z', 'ops'"
    sconn.execute(
        "INSERT INTO site_opening_hours (site_code, weekday, opens_at, closes_at, "
        f"created_at, created_by, updated_at, updated_by) VALUES ('north', 1, '08:00', "
        f"'17:00', {stamp})"
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.get_hours(sconn, "NORTH")
    sconn.execute("DELETE FROM site_opening_hours WHERE site_code = 'north'")
    sconn.execute(
        "INSERT INTO site_hours_profiles (site_code, timezone, note, created_at, "
        f"created_by, updated_at, updated_by) VALUES ('north', 'UTC', '', {stamp})"
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        sitehours.check_open(sconn, "NORTH", "2026-12-28T10:00:00Z")


def test_duplicate_window_rows_fail_closed(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={0: ("08:00", "17:00")})
    sconn.execute("DROP INDEX idx_site_opening_hours_day")
    sconn.execute(
        "INSERT INTO site_opening_hours (site_code, weekday, opens_at, closes_at, "
        "created_at, created_by, updated_at, updated_by) VALUES ('NORTH', 0, '09:00', "
        "'18:00', '2026-01-01T00:00:00Z', 'ops', '2026-01-01T00:00:00Z', 'ops')"
    )
    sconn.commit()
    with pytest.raises(DatabaseError, match="two windows"):
        sitehours.get_hours(sconn, "NORTH")


def test_calendar_edge_instants_do_not_crash_raw(sconn: sqlite3.Connection) -> None:
    _profile(sconn, days={4: ("08:00", "17:00")})
    # 9999-12-31 is a Friday; the next flip is past the calendar.
    edge = sitehours.check_open(sconn, "NORTH", "9999-12-31T23:59:00Z")
    assert edge["open"] is False
    assert edge["next_change_utc"] is None
    # A positive-offset zone pushes the local time past year 9999:
    # typed refusal, never a raw OverflowError.
    sitehours.set_timezone(sconn, "NORTH", "Pacific/Kiritimati")
    with pytest.raises(ValidationError, match="instant"):
        sitehours.check_open(sconn, "NORTH", "9999-12-31T23:00:00Z")


# --- seeded invariants -----------------------------------------------------


def _model_open(windows: dict[int, tuple[int, int]], local: datetime) -> bool:
    minute = local.hour * 60 + local.minute
    today = windows.get(local.weekday())
    if today is not None:
        opens, closes = today
        if opens <= minute and (minute < closes if closes > opens else True):
            return True
    yesterday = windows.get((local.weekday() - 1) % 7)
    return bool(yesterday and yesterday[1] < yesterday[0] and minute < yesterday[1])


def test_seeded_patterns_reconcile_with_model(sconn: sqlite3.Connection) -> None:
    rng = random.Random(20261227)
    zones = ["UTC", "Europe/Berlin", "Africa/Cairo", "Australia/Sydney", "Asia/Kathmandu"]
    for trial in range(12):
        zone_name = rng.choice(zones)
        windows: dict[int, tuple[int, int]] = {}
        sitehours.set_timezone(sconn, "NORTH", zone_name)
        for weekday in range(7):
            sitehours.close_day(sconn, "NORTH", weekday)
            if rng.random() < 0.75:
                opens = rng.randrange(0, 24 * 60 - 30, 15)
                length = rng.randrange(30, 20 * 60, 15)
                closes = (opens + length) % (24 * 60)
                if closes == opens:
                    closes = (closes + 30) % (24 * 60)
                windows[weekday] = (opens, closes)
                sitehours.set_day(
                    sconn,
                    "NORTH",
                    weekday,
                    f"{opens // 60:02d}:{opens % 60:02d}",
                    f"{closes // 60:02d}:{closes % 60:02d}",
                )
        zone = ZoneInfo(zone_name)
        base = datetime(2026, 3, 23, tzinfo=UTC) + timedelta(days=trial)
        for _ in range(14):
            moment = base + timedelta(minutes=rng.randrange(0, 14 * 24 * 60))
            result = sitehours.check_open(sconn, "NORTH", moment)
            expected = _model_open(windows, moment.astimezone(zone))
            assert result["open"] is expected
            change = result["next_change_utc"]
            if change is None:
                continue
            flip = parse_ts(change)
            assert flip > moment
            assert _model_open(windows, flip.astimezone(zone)) is not expected
            minute_before = flip - timedelta(minutes=1)
            if minute_before > moment:
                assert _model_open(windows, minute_before.astimezone(zone)) is expected
            assert result["next_change_to"] == ("closed" if expected else "open")
