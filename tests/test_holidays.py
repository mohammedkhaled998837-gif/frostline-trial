"""Service tests for the holiday calendar."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest

from frostline import holidays, sites
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.holidays_schema import apply_holidays_schema


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_holidays_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    yield conn


def _christmas(conn: sqlite3.Connection) -> dict:
    return holidays.create_holiday(
        conn, "2026-12-25", "Christmas  Day", recurring=True, actor="ops"
    )


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS holidays")
    conn.commit()
    with pytest.raises(DatabaseError, match="holiday tables are missing"):
        holidays.create_holiday(conn, "2026-12-25", "Christmas Day")
    apply_holidays_schema(conn)
    apply_holidays_schema(conn)  # second apply is a no-op
    assert holidays.create_holiday(conn, "2026-12-25", "Christmas Day")["name"] == "Christmas Day"


def test_create_canonicalises_and_audits(hconn: sqlite3.Connection) -> None:
    created = _christmas(hconn)
    assert created["name"] == "Christmas Day"
    assert created["date"] == "2026-12-25"
    assert created["stored_date"] == "2026-12-25"
    assert created["site_code"] is None
    assert created["recurring"] is True
    assert created["created_by"] == "ops"
    shown = holidays.get_holiday(hconn, "2026-12-25", "christmas day")
    assert shown["id"] == created["id"]
    audit = hconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'holiday'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("holiday.created", "global/2026-12-25/Christmas Day")
    ]


def test_identity_is_date_name_and_site(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    with pytest.raises(ConflictError, match="already has"):
        holidays.create_holiday(hconn, "2026-12-25", "CHRISTMAS DAY")
    site_copy = holidays.create_holiday(hconn, "2026-12-25", "Christmas Day", site_code="north")
    assert site_copy["site_code"] == "NORTH"
    other_name = holidays.create_holiday(hconn, "2026-12-25", "Boxing Day")
    assert other_name["name"] == "Boxing Day"
    with pytest.raises(NotFoundError, match="site"):
        holidays.create_holiday(hconn, "2026-12-26", "Regional day", site_code="EAST")


def test_create_validation(hconn: sqlite3.Connection) -> None:
    for bad_date in ("25-12-2026", "2026-02-30", "", 20261225):
        with pytest.raises(ValidationError, match="holiday date"):
            holidays.create_holiday(hconn, bad_date, "Day")  # type: ignore[arg-type]
    for bad_name in ("", "   ", "Bad\nname", "x" * 121, "Bad\u202ename"):
        with pytest.raises(ValidationError, match="holiday name"):
            holidays.create_holiday(hconn, "2026-12-25", bad_name)
    with pytest.raises(ValidationError, match="recurring must be true or false"):
        holidays.create_holiday(hconn, "2026-12-25", "Day", recurring=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="holiday note"):
        holidays.create_holiday(hconn, "2026-12-25", "Day", note="x" * 501)
    assert holidays.list_holidays(hconn) == []


def test_list_expands_recurring_into_a_year(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    holidays.create_holiday(hconn, "2026-08-15", "Summer shutdown", site_code="NORTH")
    stored = holidays.list_holidays(hconn)
    assert [entry["name"] for entry in stored] == ["Summer shutdown", "Christmas Day"]
    in_2027 = holidays.list_holidays(hconn, year=2027)
    assert [(entry["date"], entry["stored_date"]) for entry in in_2027] == [
        ("2027-12-25", "2026-12-25")
    ]
    north_2026 = holidays.list_holidays(hconn, year=2026, site_code="NORTH")
    assert [entry["name"] for entry in north_2026] == ["Summer shutdown", "Christmas Day"]
    south_2026 = holidays.list_holidays(hconn, year=2026, site_code="SOUTH")
    assert [entry["name"] for entry in south_2026] == ["Christmas Day"]
    with pytest.raises(ValidationError, match="year"):
        holidays.list_holidays(hconn, year=0)


def test_leap_day_recurring_observed_on_feb_28(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2028-02-29", "Leap closure", recurring=True)
    in_2029 = holidays.list_holidays(hconn, year=2029)
    assert [entry["date"] for entry in in_2029] == ["2029-02-28"]
    assert holidays.is_business_day(hconn, "2029-02-28")["is_holiday"] is True
    assert holidays.is_business_day(hconn, "2028-02-28")["is_holiday"] is False
    assert holidays.is_business_day(hconn, "2028-02-29")["is_holiday"] is True


def test_is_business_day(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    holidays.create_holiday(hconn, "2026-12-24", "North shutdown", site_code="NORTH")
    friday = holidays.is_business_day(hconn, "2026-12-25")
    assert friday["weekday"] == "Friday"
    assert friday["is_holiday"] is True
    assert friday["is_business_day"] is False
    saturday = holidays.is_business_day(hconn, "2026-12-26")
    assert saturday["is_weekend"] is True
    assert saturday["is_business_day"] is False
    north_thursday = holidays.is_business_day(hconn, "2026-12-24", site_code="NORTH")
    assert north_thursday["is_business_day"] is False
    south_thursday = holidays.is_business_day(hconn, "2026-12-24", site_code="SOUTH")
    assert south_thursday["is_business_day"] is True
    monday = holidays.is_business_day(hconn, "2026-12-28")
    assert monday["is_business_day"] is True
    assert monday["holidays"] == []


def test_business_day_count(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    holidays.create_holiday(hconn, "2026-12-24", "North shutdown", site_code="NORTH")
    december = holidays.business_day_count(hconn, "2026-12-01", "2026-12-31")
    assert december["calendar_days"] == 31
    assert december["weekend_days"] == 8
    assert december["holiday_days"] == 1
    assert december["business_days"] == 22
    north = holidays.business_day_count(hconn, "2026-12-01", "2026-12-31", site_code="NORTH")
    assert north["business_days"] == 21
    with pytest.raises(ValidationError, match="before period start"):
        holidays.business_day_count(hconn, "2026-12-31", "2026-12-01")


def test_add_and_next_business_day(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    assert holidays.add_business_days(hconn, "2026-12-24", 1)["result_date"] == "2026-12-28"
    assert holidays.add_business_days(hconn, "2026-12-28", -1)["result_date"] == "2026-12-24"
    assert holidays.add_business_days(hconn, "2026-12-25", 0)["result_date"] == "2026-12-25"
    assert holidays.next_business_day(hconn, "2026-12-24")["next_business_day"] == "2026-12-28"
    inclusive = holidays.next_business_day(hconn, "2026-12-24", inclusive=True)
    assert inclusive["next_business_day"] == "2026-12-24"
    with pytest.raises(ValidationError, match="days must be"):
        holidays.add_business_days(hconn, "2026-12-24", 3661)


def test_update_move_and_noop(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    noop = holidays.update_holiday(hconn, "2026-12-25", "Christmas Day", recurring=True)
    assert noop["changed"] == []
    moved = holidays.update_holiday(
        hconn,
        "2026-12-25",
        "Christmas Day",
        new_site_code="NORTH",
        note="North only this year",
    )
    assert moved["changed"] == ["site_code", "note"]
    assert moved["site_code"] == "NORTH"
    assert holidays.is_business_day(hconn, "2026-12-25", site_code="SOUTH")["is_business_day"]
    back = holidays.update_holiday(
        hconn, "2026-12-25", "Christmas Day", site_code="NORTH", new_site_code=None
    )
    assert back["changed"] == ["site_code"]
    assert back["site_code"] is None
    holidays.create_holiday(hconn, "2026-12-26", "Boxing Day")
    with pytest.raises(ConflictError, match="already has"):
        holidays.update_holiday(
            hconn, "2026-12-25", "Christmas Day", new_date="2026-12-26", new_name="Boxing Day"
        )
    actions = [
        entry["action"]
        for entry in hconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'holiday' ORDER BY id"
        ).fetchall()
    ]
    assert actions == [
        "holiday.created",
        "holiday.updated",
        "holiday.updated",
        "holiday.created",
    ]


def test_delete_holiday(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    deleted = holidays.delete_holiday(hconn, "2026-12-25", "Christmas Day", actor="ops")
    assert deleted["deleted"] is True
    assert holidays.is_business_day(hconn, "2026-12-25")["is_business_day"] is True
    with pytest.raises(NotFoundError, match="holiday"):
        holidays.get_holiday(hconn, "2026-12-25", "Christmas Day")
    recreated = holidays.create_holiday(hconn, "2026-12-25", "Christmas Day")
    assert recreated["recurring"] is False


def test_corrupt_stored_row_fails_closed(hconn: sqlite3.Connection) -> None:
    _christmas(hconn)
    hconn.execute("UPDATE holidays SET site_code = 'north'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidays.list_holidays(hconn)
