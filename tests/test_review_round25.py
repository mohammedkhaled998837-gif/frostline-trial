"""Adversarial review round 25: units of measure and holidays."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from cli_helpers import run
from frostline import db as db_module
from frostline import holidays, sites, units
from frostline.errors import ConflictError, DatabaseError, ValidationError
from frostline.holidays_schema import apply_holidays_schema
from frostline.units_schema import apply_units_schema


@pytest.fixture()
def rconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_units_schema(conn)
    apply_holidays_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    yield conn


def _audit_count(conn: sqlite3.Connection, entity: str) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM audit_log WHERE entity = ?", (entity,)).fetchone()
    return int(row["n"])


def test_unit_actor_hostile_text_refused_before_any_mutation(
    rconn: sqlite3.Connection,
) -> None:
    units.seed_standard_units(rconn)
    before = _audit_count(rconn, "unit")
    for actor in ("ops\u202e", "ops\u200b", "ops\u2060", "ops\ud800"):
        with pytest.raises(ValidationError, match="actor"):
            units.create_unit(rconn, "case24", "case of 24", "count", actor=actor)
        # Even a no-op or an idempotent seed judges the actor first.
        with pytest.raises(ValidationError, match="actor"):
            units.update_unit(rconn, "kg", name="kilogram", actor=actor)
        with pytest.raises(ValidationError, match="actor"):
            units.seed_standard_units(rconn, actor=actor)
        with pytest.raises(ValidationError, match="actor"):
            units.reactivate_unit(rconn, "kg", actor=actor)
    assert units.get_unit(rconn, "kg")["status"] == "active"
    with pytest.raises(Exception, match="not found"):
        units.get_unit(rconn, "case24")
    assert _audit_count(rconn, "unit") == before


def test_factor_and_quantity_must_be_ascii_digits(rconn: sqlite3.Connection) -> None:
    units.seed_standard_units(rconn)
    for bad in ("\u0661/\u0662", "\u0661.\u0665", "1/\u0662"):
        with pytest.raises(ValidationError, match="factor"):
            units.parse_factor(bad)
    with pytest.raises(ValidationError, match="quantity"):
        units.convert(rconn, "\u0661\u0662", "kg", "g")


def test_list_units_orders_by_exact_factor_not_float(rconn: sqlite3.Connection) -> None:
    # Distinct rationals that collapse to one double: aaa is the
    # larger factor, so exact ordering puts zzz first despite codes.
    units.create_unit(rconn, "aaa", "a", "count", factor_num=999_999_999_999_999, factor_den=10**15)
    units.create_unit(
        rconn,
        "zzz",
        "z",
        "count",
        factor_num=999_999_999_999_998,
        factor_den=999_999_999_999_999,
    )
    listed = units.list_units(rconn, dimension="count")
    assert [entry["code"] for entry in listed] == ["zzz", "aaa"]
    assert [entry["code"] for entry in units.list_units(rconn, dimension="count", limit=1)] == [
        "zzz"
    ]


def test_factor_one_alias_is_not_the_base_unit(rconn: sqlite3.Connection) -> None:
    alias = units.create_unit(rconn, "kilo2", "second kilo", "mass")
    assert alias["is_base"] is False
    assert units.create_unit(rconn, "kg", "kilogram", "mass")["is_base"] is True


def test_corrupt_unit_rows_fail_closed(rconn: sqlite3.Connection) -> None:
    units.create_unit(rconn, "tote", "tote", "volume", factor_num=600)
    corruptions = [
        ("code", "tote\n"),
        ("name", "  tote  box "),
        ("name", "   "),
        ("description", "bad\u202enote"),
        ("created_at", "garbage"),
        ("created_at", "2026-12-26"),
        ("updated_at", "2020-01-01T00:00:00Z"),
        ("created_by", ""),
        ("retired_reason", "stale reason"),
    ]
    original = dict(rconn.execute("SELECT * FROM units_of_measure WHERE code = 'tote'").fetchone())
    for field, value in corruptions:
        rconn.execute(f"UPDATE units_of_measure SET {field} = ? WHERE code LIKE 'tote%'", (value,))
        rconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            units.list_units(rconn, include_retired=True)
        rconn.execute(
            "UPDATE units_of_measure SET code = ?, name = ?, description = ?, "
            "created_at = ?, updated_at = ?, created_by = ?, retired_reason = ?",
            (
                original["code"],
                original["name"],
                original["description"],
                original["created_at"],
                original["updated_at"],
                original["created_by"],
                original["retired_reason"],
            ),
        )
        rconn.commit()
    assert units.get_unit(rconn, "tote")["name"] == "tote"


def test_add_business_days_crosses_a_long_shutdown(rconn: sqlite3.Connection) -> None:
    start = date(2027, 1, 4)  # a Monday
    for offset in range(500):
        day = start + timedelta(days=offset)
        holidays.create_holiday(rconn, day.isoformat(), f"Shutdown {offset}")
    result = holidays.add_business_days(rconn, "2027-01-01", 1)["result_date"]
    # The first working day after the shutdown, not a date inside it
    # that merely fell outside the precomputed holiday window.
    assert holidays.is_business_day(rconn, result)["is_business_day"] is True
    assert result >= (start + timedelta(days=500)).isoformat()
    backwards = holidays.add_business_days(rconn, result, -1)["result_date"]
    assert backwards == "2027-01-01"


def test_holiday_name_lookalikes_cannot_shadow(rconn: sqlite3.Connection) -> None:
    holidays.create_holiday(rconn, "2027-12-25", "Kevin Day")
    for bad in ("\u212aevin Day", "Kevin\u2060 Day", "Kevin\u00ad Day", "Kevin\u200e Day"):
        with pytest.raises(ValidationError, match="holiday name"):
            holidays.create_holiday(rconn, "2027-12-25", bad)
    # A genuine non-ASCII name still works.
    created = holidays.create_holiday(
        rconn, "2027-04-01", "\u0639\u064a\u062f \u0627\u0644\u0641\u0637\u0631"
    )
    assert created["name"].startswith("\u0639")


def test_holiday_occurrence_collision_refused(rconn: sqlite3.Connection) -> None:
    holidays.create_holiday(rconn, "2026-12-25", "Christmas Day", recurring=True)
    with pytest.raises(ConflictError, match="already has"):
        holidays.create_holiday(rconn, "2027-12-25", "christmas day")
    with pytest.raises(ConflictError, match="already has"):
        holidays.create_holiday(rconn, "2028-12-25", "Christmas Day", recurring=True)
    # The same name on another site's calendar stays a different entry.
    site_copy = holidays.create_holiday(rconn, "2027-12-25", "Christmas Day", site_code="NORTH")
    assert site_copy["site_code"] == "NORTH"
    holidays.create_holiday(rconn, "2027-12-26", "Boxing Day")
    with pytest.raises(ConflictError, match="already has"):
        holidays.update_holiday(
            rconn,
            "2027-12-26",
            "Boxing Day",
            new_date="2027-12-25",
            new_name="Christmas Day",
        )


def test_corrupt_holiday_rows_fail_closed_everywhere(rconn: sqlite3.Connection) -> None:
    holidays.create_holiday(rconn, "2027-12-25", "Christmas Day")
    corruptions = [
        ("name", "Christmas  Day"),
        ("note", "bad\u202enote"),
        ("created_at", "garbage"),
        ("updated_at", "2020-01-01T00:00:00Z"),
        ("created_by", ""),
        ("holiday_date", "20271225"),
    ]
    original = dict(rconn.execute("SELECT * FROM holidays").fetchone())
    for field, value in corruptions:
        rconn.execute(f"UPDATE holidays SET {field} = ?", (value,))
        rconn.commit()
        with pytest.raises(DatabaseError, match="incoherent"):
            holidays.list_holidays(rconn)
        with pytest.raises(DatabaseError, match="incoherent"):
            holidays.is_business_day(rconn, "2027-01-04")
        with pytest.raises(DatabaseError, match="incoherent"):
            holidays.business_day_count(rconn, "2027-01-01", "2027-01-31")
        rconn.execute(
            "UPDATE holidays SET holiday_date = ?, name = ?, note = ?, "
            "created_at = ?, updated_at = ?, created_by = ?",
            (
                original["holiday_date"],
                original["name"],
                original["note"],
                original["created_at"],
                original["updated_at"],
                original["created_by"],
            ),
        )
        rconn.commit()
    assert holidays.get_holiday(rconn, "2027-12-25", "Christmas Day")["name"] == "Christmas Day"


def test_holiday_cli_conflicting_flags_refused(tmp_path: Path) -> None:
    path = tmp_path / "warehouse.db"
    conn = db_module.connect(path)
    apply_holidays_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    holidays.create_holiday(conn, "2026-12-25", "Christmas Day")
    conn.close()
    for argv in (
        ("holidays", "update", "2026-12-25", "Christmas Day", "--recurring", "--once"),
        (
            "holidays",
            "update",
            "2026-12-25",
            "Christmas Day",
            "--new-site",
            "NORTH",
            "--global",
        ),
    ):
        with pytest.raises(SystemExit) as excinfo:
            run(path, *argv)
        assert excinfo.value.code == 2
