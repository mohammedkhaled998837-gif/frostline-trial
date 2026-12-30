"""Deep boundary tests: conversion exactness and business-day arithmetic,
plus seeded invariants reconciled against independent models."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from frostline import holidays, sites, units
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.holidays_schema import apply_holidays_schema
from frostline.units_schema import apply_units_schema


@pytest.fixture()
def uconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_units_schema(conn)
    yield conn


@pytest.fixture()
def seeded(uconn: sqlite3.Connection) -> sqlite3.Connection:
    units.seed_standard_units(uconn)
    return uconn


@pytest.fixture()
def hconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_holidays_schema(conn)
    sites.create_site(conn, code="NORTH", name="North cold store")
    sites.create_site(conn, code="SOUTH", name="South cold store")
    yield conn


def _audit_count(conn: sqlite3.Connection, entity: str) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM audit_log WHERE entity = ?", (entity,)).fetchone()
    return int(row["n"])


def test_unit_code_bounds_and_punctuation(uconn: sqlite3.Connection) -> None:
    assert units.create_unit(uconn, "x", "single", "count")["code"] == "x"
    longest = "a" * 16
    assert units.create_unit(uconn, longest, "long", "count")["code"] == longest
    punctuated = units.create_unit(uconn, "Case.24/pk-1_2", "case", "count", factor_num=24)
    assert punctuated["code"] == "Case.24/pk-1_2"  # stored as typed
    assert units.get_unit(uconn, "case.24/PK-1_2")["id"] == punctuated["id"]
    for bad in ("a" * 17, ".kg", "-kg", "/kg", "_kg", "k g", "kg!", "\u212ag", "", 42, None):
        with pytest.raises(ValidationError, match="unit code"):
            units.create_unit(uconn, bad, "bad", "mass")  # type: ignore[arg-type]
    assert len(units.list_units(uconn)) == 3


def test_unit_name_and_text_bounds_count_after_collapse(uconn: sqlite3.Connection) -> None:
    exact = units.create_unit(uconn, "aa", "n" * 80, "mass", description="d" * 500)
    assert len(exact["name"]) == 80
    spaced = units.create_unit(uconn, "bb", "  alpha     beta  ", "mass")
    assert spaced["name"] == "alpha beta"
    with pytest.raises(ValidationError, match="unit name"):
        units.create_unit(uconn, "cc", "n" * 81, "mass")
    with pytest.raises(ValidationError, match="description"):
        units.create_unit(uconn, "cc", "fine", "mass", description="d" * 501)
    with pytest.raises(ValidationError, match="unit name"):
        units.create_unit(uconn, "cc", "bad\u202ename", "mass")
    with pytest.raises(ValidationError, match="description"):
        units.create_unit(uconn, "cc", "fine", "mass", description="bad\x01text")
    assert [entry["code"] for entry in units.list_units(uconn)] == ["aa", "bb"]


def test_factor_bounds_and_reduction(uconn: sqlite3.Connection) -> None:
    tiny = units.create_unit(uconn, "tiny", "tiny", "mass", factor_num=1, factor_den=10**15)
    assert tiny["factor"] == "1/1000000000000000"
    huge = units.create_unit(uconn, "huge", "huge", "mass", factor_num=10**15, factor_den=1)
    assert huge["factor"] == "1000000000000000"
    big = 999_999_999_999_999
    reduced = units.create_unit(uconn, "red", "reduced", "mass", factor_num=big, factor_den=big)
    assert (reduced["factor_num"], reduced["factor_den"]) == (1, 1)
    for num, den in ((1, 10**15 + 1), (10**15 + 1, 1), ("2", 1), (2, None), (2, 2.0)):
        with pytest.raises(ValidationError, match="factor"):
            units.create_unit(uconn, "bad", "bad", "mass", factor_num=num, factor_den=den)  # type: ignore[arg-type]


def test_parse_factor_boundaries() -> None:
    assert units.parse_factor(".5") == (1, 2)
    assert units.parse_factor("5.") == (5, 1)
    assert units.parse_factor("+2.50") == (5, 2)
    assert units.parse_factor("1e-15") == (1, 10**15)
    assert units.parse_factor("0.000000000000001") == (1, 10**15)
    assert units.parse_factor("1000000000000000/1") == (10**15, 1)
    assert units.parse_factor("2/4") == (1, 2)
    for bad in (
        "1e-16",
        "1000000000000001/1",
        "1/1000000000000001",
        "1/-2",
        "-1/2",
        "0.123456789012345678901234567890",
        "1e16",
        "1 / ",
        "/2",
        "1.2.3",
        2.5,
        None,
    ):
        with pytest.raises(ValidationError, match="factor"):
            units.parse_factor(bad)  # type: ignore[arg-type]


def test_seed_keeps_retired_and_renamed_standards(uconn: sqlite3.Connection) -> None:
    units.create_unit(uconn, "lb", "house pound", "mass", factor_num=45359237, factor_den=100000000)
    units.retire_unit(uconn, "lb", reason="metric only")
    seeded = units.seed_standard_units(uconn)
    assert "lb" in seeded["existing"]
    pound = units.get_unit(uconn, "lb")
    assert pound["name"] == "house pound"  # not overwritten
    assert pound["status"] == "retired"  # seed does not resurrect
    audits = _audit_count(uconn, "unit")
    assert units.seed_standard_units(uconn)["created"] == []
    assert _audit_count(uconn, "unit") == audits  # idempotent seed writes no audit


def test_seed_multiple_conflicts_abort_atomically(uconn: sqlite3.Connection) -> None:
    units.create_unit(uconn, "lb", "house pound", "mass", factor_num=1, factor_den=2)
    units.create_unit(uconn, "gal", "house gallon", "volume", factor_num=4)
    with pytest.raises(ConflictError, match=r"different definition: (gal, lb|lb, gal)"):
        units.seed_standard_units(uconn)
    assert sorted(entry["code"] for entry in units.list_units(uconn)) == ["gal", "lb"]


@pytest.mark.parametrize(
    ("quantity", "source", "target", "exact"),
    [
        (16, "oz", "lb", "1"),
        (1, "gal", "floz", "128"),
        (1, "gross", "dz", "12"),
        (1, "t", "mg", "1000000000"),
        (1, "mg", "t", "1/1000000000"),
        ("0.1", "kg", "g", "100"),
        (3, "pair", "dz", "1/2"),
        (1, "cl", "ml", "10"),
        (1000, "ml", "L", "1"),
        (2, "dz", "gross", "1/6"),
        (1, "oz", "g", "45359237/1600000"),
        (1, "floz", "ml", "473176473/16000000"),
        ("2.5", "t", "kg", "2500"),
        (7, "ea", "pair", "7/2"),
    ],
)
def test_conversion_exact_identities(
    seeded: sqlite3.Connection, quantity: object, source: str, target: str, exact: str
) -> None:
    converted = units.convert(seeded, quantity, source, target)  # type: ignore[arg-type]
    assert converted["result_exact"] == exact


def test_conversion_rounding_ties_and_carry(seeded: sqlite3.Connection) -> None:
    third = units.create_unit(seeded, "third", "third", "count", factor_num=1, factor_den=3)
    assert third["factor_decimal"] == "0.333333333333333"
    assert third["is_base"] is False
    alias = units.create_unit(seeded, "each2", "each alias", "count", factor_num=3, factor_den=3)
    assert alias["is_base"] is False  # factor 1, but not the dimension's anchor code
    units.create_unit(seeded, "eighth", "eighth", "count", factor_num=1, factor_den=8)
    assert units.convert(seeded, 1, "third", "ea", places=12)["result"] == "0.333333333333"
    assert units.convert(seeded, 2, "third", "ea", places=12)["result"] == "0.666666666667"
    assert units.convert(seeded, 1, "third", "ea", places=0)["result"] == "0"
    assert units.convert(seeded, 1, "eighth", "ea", places=2)["result"] == "0.13"  # 0.125 tie up
    assert units.convert(seeded, -1, "eighth", "ea", places=2)["result"] == "-0.13"
    assert units.convert(seeded, 3, "eighth", "ea", places=2)["result"] == "0.38"
    assert units.convert(seeded, "0.1249999", "ea", "ea", places=2)["result"] == "0.12"
    carry = units.convert(seeded, "0.9999995", "ea", "ea", places=6)
    assert carry["result"] == "1.000000"
    assert carry["result_exact"] == "1999999/2000000"
    tiny_negative = units.convert(seeded, "-0.0000001", "ea", "ea", places=6)
    assert tiny_negative["result"] == "0.000000"  # never negative zero
    assert tiny_negative["result_exact"] == "-1/10000000"


def test_quantity_bounds_and_spellings(seeded: sqlite3.Connection) -> None:
    assert units.convert(seeded, "1000000000000000", "ea", "ea")["result_exact"] == str(10**15)
    assert units.convert(seeded, "-1e15", "ea", "ea")["quantity"] == "-1000000000000000"
    assert units.convert(seeded, ".5", "kg", "g")["result"] == "500.000000"
    assert units.convert(seeded, "+2.50", "kg", "g")["quantity"] == "2.5"
    assert units.convert(seeded, "1e3", "g", "kg")["result"] == "1.000000"
    smallest = units.convert(seeded, "0.000000000000000001", "kg", "g")
    assert smallest["result_exact"] == "1/1000000000000000"
    # Trailing zeros are not extra decimal places of value.
    assert units.convert(seeded, "0.1000000000000000000", "kg", "g")["result"] == "100.000000"
    assert units.convert(seeded, "10E-19", "kg", "g")["result_exact"] == "1/1000000000000000"
    for bad in (
        "1000000000000000.1",
        "-1000000000000001",
        "0.0000000000000000001",
        "1,000",
        "inf",
        Decimal("NaN"),
        Decimal("Infinity"),
        Fraction(1, 2),
        None,
        [1],
    ):
        with pytest.raises(ValidationError, match="quantity"):
            units.convert(seeded, bad, "kg", "g")  # type: ignore[arg-type]


def test_quantity_presentation_keeps_every_digit(seeded: sqlite3.Connection) -> None:
    typed = "123456789012345.123456789012345678"
    converted = units.convert(seeded, typed, "ea", "ea", places=12)
    assert converted["quantity"] == typed
    assert converted["result"] == "123456789012345.123456789012"
    exact = Fraction(Decimal(typed))
    assert converted["result_exact"] == f"{exact.numerator}/{exact.denominator}"


def test_conversion_at_extreme_factors(seeded: sqlite3.Connection) -> None:
    converted = units.convert(seeded, "1000000000000000", "t", "mg")
    assert converted["result_exact"] == str(10**24)
    assert converted["result"] == "1000000000000000000000000.000000"
    inverse = units.convert(seeded, "0.000000000000000001", "mg", "t", places=12)
    assert inverse["result"] == "0.000000000000"
    assert inverse["result_exact"] == "1/1000000000000000000000000000"


def test_conversion_refusal_precedence(seeded: sqlite3.Connection) -> None:
    units.retire_unit(seeded, "lb")
    # Dimension mismatch is judged before retirement.
    with pytest.raises(ValidationError, match="cannot convert"):
        units.convert(seeded, 1, "lb", "L")
    with pytest.raises(StateError, match="retired"):
        units.convert(seeded, 1, "kg", "lb")
    with pytest.raises(StateError, match="retired"):
        units.convert(seeded, 1, "lb", "lb")
    with pytest.raises(ValidationError, match="unit code"):
        units.convert(seeded, 1, "k g", "g")
    with pytest.raises(NotFoundError, match="unit not found"):
        units.convert(seeded, 1, "stone", "g")
    for bad_places in (-1, 13, "6", 6.0, None):
        with pytest.raises(ValidationError, match="places"):
            units.convert(seeded, 1, "kg", "g", places=bad_places)  # type: ignore[arg-type]
    assert units.convert(seeded, "2.5", "kg", "kg")["result_exact"] == "5/2"


def test_list_orders_by_exact_factor_not_float(uconn: sqlite3.Connection) -> None:
    # These factors differ by ~1e-30; as floats they are both 1.0, so
    # float ordering would fall back to code order and put aaa first.
    units.create_unit(uconn, "aaa", "a", "mass", factor_num=10**15 - 1, factor_den=10**15 - 2)
    units.create_unit(uconn, "zzz", "z", "mass", factor_num=10**15, factor_den=10**15 - 1)
    units.create_unit(uconn, "kg", "kilogram", "mass")
    assert [e["code"] for e in units.list_units(uconn, dimension="mass")] == ["kg", "zzz", "aaa"]
    page = units.list_units(uconn, dimension="MASS", limit=2, offset=1)
    assert [entry["code"] for entry in page] == ["zzz", "aaa"]
    assert units.list_units(uconn, limit=2, offset=10_000) == []
    for kwargs in ({"limit": 0}, {"limit": True}, {"offset": -1}, {"include_retired": 1}):
        with pytest.raises(ValidationError):
            units.list_units(uconn, **kwargs)  # type: ignore[arg-type]


def test_update_retire_reactivate_boundaries(seeded: sqlite3.Connection) -> None:
    units.retire_unit(seeded, "oz", reason="r" * 500)
    # A retired unit's wording can still be corrected.
    updated = units.update_unit(seeded, "oz", description="still readable")
    assert updated["changed"] == ["description"]
    assert updated["status"] == "retired"
    cleared = units.update_unit(seeded, "oz", description="")
    assert cleared["changed"] == ["description"]
    noop = units.update_unit(seeded, "oz", name="ounce", description="")
    assert noop["changed"] == []
    with pytest.raises(ValidationError, match="reason"):
        units.retire_unit(seeded, "lb", reason="r" * 501)
    with pytest.raises(StateError, match="base unit"):
        units.retire_unit(seeded, "KG")  # case variant of the base code
    with pytest.raises(StateError, match="base unit"):
        units.retire_unit(seeded, "l")
    audits = _audit_count(seeded, "unit")
    units.reactivate_unit(seeded, "oz")
    units.reactivate_unit(seeded, "oz")  # idempotent, no second audit
    assert _audit_count(seeded, "unit") == audits + 1


def test_corrupt_stored_units_fail_closed(seeded: sqlite3.Connection) -> None:
    seeded.execute("UPDATE units_of_measure SET code = 'g\n' WHERE code = 'g'")
    seeded.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        units.list_units(seeded, dimension="mass")
    seeded.execute("UPDATE units_of_measure SET code = 'g', name = 'gram  unit' WHERE code = 'g\n'")
    seeded.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        units.get_unit(seeded, "g")


def test_seeded_conversion_round_trips_and_chains(seeded: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    by_dimension: dict[str, list[dict]] = {}
    for entry in units.list_units(seeded, limit=500):
        by_dimension.setdefault(entry["dimension"], []).append(entry)
    for _ in range(60):
        dimension = rng.choice(sorted(by_dimension))
        source, target, third = (rng.choice(by_dimension[dimension]) for _ in range(3))
        quantity = Decimal(rng.randrange(-1_000_000, 1_000_001)) / Decimal(1000)
        places = rng.randrange(0, 13)
        converted = units.convert(seeded, quantity, source["code"], target["code"], places=places)
        exact = Fraction(converted["result_exact"])
        source_factor = Fraction(source["factor_num"], source["factor_den"])
        target_factor = Fraction(target["factor_num"], target["factor_den"])
        assert exact == Fraction(quantity) * source_factor / target_factor
        # Rounded presentation is within half a unit of the last place.
        assert abs(Fraction(Decimal(converted["result"])) - exact) <= Fraction(1, 2 * 10**places)
        # Chaining through a third unit composes exactly.
        onward = units.convert(seeded, quantity, source["code"], third["code"])
        third_factor = Fraction(third["factor_num"], third["factor_den"])
        assert Fraction(onward["result_exact"]) == exact * target_factor / third_factor


def test_holiday_name_note_actor_bounds(hconn: sqlite3.Connection) -> None:
    exact = holidays.create_holiday(hconn, "2027-01-01", "n" * 120, note="x" * 500)
    assert len(exact["name"]) == 120
    spaced = holidays.create_holiday(hconn, "2027-01-02", "  alpha     beta  ")
    assert spaced["name"] == "alpha beta"
    for bad_name in ("n" * 121, "bad\u200bname", "bad\ud800name", 42, None):
        with pytest.raises(ValidationError, match="holiday name"):
            holidays.create_holiday(hconn, "2027-01-03", bad_name)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="holiday note"):
        holidays.create_holiday(hconn, "2027-01-03", "Day", note="x" * 501)
    with pytest.raises(ValidationError, match="actor"):
        holidays.create_holiday(hconn, "2027-01-03", "Day", actor="bad\u202eactor")
    assert len(holidays.list_holidays(hconn)) == 2  # refusals created nothing


def test_holiday_date_bounds_and_leap_validity(hconn: sqlite3.Connection) -> None:
    assert holidays.create_holiday(hconn, "0001-01-01", "First")["date"] == "0001-01-01"
    assert holidays.create_holiday(hconn, "9999-12-31", "Last")["date"] == "9999-12-31"
    assert holidays.create_holiday(hconn, "2000-02-29", "Leap")["date"] == "2000-02-29"
    for bad in ("2029-02-29", "2100-02-29", "2027-04-31", "2027-13-01", "2027-1-1"):
        with pytest.raises(ValidationError, match="holiday date"):
            holidays.create_holiday(hconn, bad, "Day")


def test_recurring_expansion_across_years_and_centuries(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2096-02-29", "Leap closure", recurring=True)
    holidays.create_holiday(hconn, "2026-06-15", "One off")
    assert holidays.list_holidays(hconn, year=2095) == []  # before first occurrence
    assert [e["date"] for e in holidays.list_holidays(hconn, year=2096)] == ["2096-02-29"]
    # 2100 is not a leap year (century rule): observed on 28 February.
    assert [e["date"] for e in holidays.list_holidays(hconn, year=2100)] == ["2100-02-28"]
    assert [e["date"] for e in holidays.list_holidays(hconn, year=2104)] == ["2104-02-29"]
    assert [e["date"] for e in holidays.list_holidays(hconn, year=2026)] == ["2026-06-15"]
    assert holidays.list_holidays(hconn, year=2027) == []  # one-off does not repeat
    for bad_year in (0, 10000, True, "2027", 2027.0):
        with pytest.raises(ValidationError, match="year"):
            holidays.list_holidays(hconn, year=bad_year)  # type: ignore[arg-type]


def test_holiday_list_ordering_and_pagination(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2027-05-01", "beta day", site_code="NORTH")
    holidays.create_holiday(hconn, "2027-05-01", "Alpha day")
    holidays.create_holiday(hconn, "2027-05-01", "alpha site", site_code="SOUTH")
    holidays.create_holiday(hconn, "2027-04-30", "Earlier")
    listed = holidays.list_holidays(hconn, year=2027)
    assert [(e["date"], e["site_code"], e["name"]) for e in listed] == [
        ("2027-04-30", None, "Earlier"),
        ("2027-05-01", None, "Alpha day"),
        ("2027-05-01", "NORTH", "beta day"),
        ("2027-05-01", "SOUTH", "alpha site"),
    ]
    page = holidays.list_holidays(hconn, year=2027, limit=2, offset=2)
    assert [e["name"] for e in page] == ["beta day", "alpha site"]
    assert holidays.list_holidays(hconn, year=2027, offset=100) == []
    with pytest.raises(NotFoundError, match="site"):
        holidays.list_holidays(hconn, site_code="EAST")


def test_business_day_flags_compose(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2026-12-26", "Saturday closure")  # a Saturday
    holidays.create_holiday(hconn, "2026-12-28", "Global closure")
    holidays.create_holiday(hconn, "2026-12-28", "North closure", site_code="NORTH")
    saturday = holidays.is_business_day(hconn, "2026-12-26")
    assert saturday["is_weekend"] is True
    assert saturday["is_holiday"] is True
    assert saturday["is_business_day"] is False
    monday_north = holidays.is_business_day(hconn, "2026-12-28", site_code="NORTH")
    assert [e["name"] for e in monday_north["holidays"]] == ["Global closure", "North closure"]
    monday_south = holidays.is_business_day(hconn, "2026-12-28", site_code="SOUTH")
    assert [e["name"] for e in monday_south["holidays"]] == ["Global closure"]
    with pytest.raises(NotFoundError, match="site"):
        holidays.is_business_day(hconn, "2026-12-28", site_code="EAST")


def test_business_day_count_boundaries(hconn: sqlite3.Connection) -> None:
    # December 2026 starts on a Tuesday: 8 weekend days, 23 weekdays.
    december = holidays.business_day_count(hconn, "2026-12-01", "2026-12-31")
    assert (december["weekend_days"], december["business_days"]) == (8, 23)
    holidays.create_holiday(hconn, "2026-12-26", "Saturday closure")
    holidays.create_holiday(hconn, "2026-12-28", "Global closure")
    holidays.create_holiday(hconn, "2026-12-28", "Second closure")
    recount = holidays.business_day_count(hconn, "2026-12-01", "2026-12-31")
    # Weekend holiday never double-counts; two names on one weekday count once.
    assert recount["holiday_days"] == 1
    assert recount["business_days"] == 22
    single = holidays.business_day_count(hconn, "2026-12-28", "2026-12-28")
    assert (single["calendar_days"], single["business_days"]) == (1, 0)
    leap_feb = holidays.business_day_count(hconn, "2028-02-01", "2028-02-29")
    assert (leap_feb["calendar_days"], leap_feb["business_days"]) == (29, 21)
    plain_feb = holidays.business_day_count(hconn, "2029-02-01", "2029-02-28")
    assert (plain_feb["calendar_days"], plain_feb["business_days"]) == (28, 20)
    start = date(2020, 1, 1)
    longest_end = (start + timedelta(days=3661)).isoformat()
    assert holidays.business_day_count(hconn, "2020-01-01", longest_end)["calendar_days"] == 3662
    with pytest.raises(ValidationError, match="longer than 3662"):
        holidays.business_day_count(hconn, "2020-01-01", (start + timedelta(days=3662)).isoformat())


def test_add_business_days_symmetry_and_starts(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2026-12-25", "Christmas Day", recurring=True)
    holidays.create_holiday(hconn, "2027-01-01", "New Year", recurring=True)
    # Starting on a holiday or weekend: the start is never counted.
    assert holidays.add_business_days(hconn, "2026-12-25", 1)["result_date"] == "2026-12-28"
    assert holidays.add_business_days(hconn, "2026-12-26", 1)["result_date"] == "2026-12-28"
    assert holidays.add_business_days(hconn, "2026-12-27", -1)["result_date"] == "2026-12-24"
    assert holidays.add_business_days(hconn, "2026-12-26", 0)["result_date"] == "2026-12-26"
    forward = holidays.add_business_days(hconn, "2026-12-21", 10)["result_date"]
    assert holidays.add_business_days(hconn, forward, -10)["result_date"] == "2026-12-21"
    inclusive = holidays.next_business_day(hconn, "2026-12-25", inclusive=True)
    assert inclusive["next_business_day"] == "2026-12-28"
    assert holidays.next_business_day(hconn, "2026-12-28", inclusive=True)["next_business_day"] == (
        "2026-12-28"
    )
    with pytest.raises(ValidationError, match="inclusive"):
        holidays.next_business_day(hconn, "2026-12-28", inclusive=1)  # type: ignore[arg-type]
    for bad_days in (3661, -3661, True, 1.5, "5", None):
        with pytest.raises(ValidationError, match="days must be"):
            holidays.add_business_days(hconn, "2026-12-21", bad_days)  # type: ignore[arg-type]


def test_add_business_days_at_calendar_edges(hconn: sqlite3.Connection) -> None:
    # 9999-12-31 is a Friday and 0001-01-01 a Monday: one step in
    # from either edge lands inside the calendar and must work.
    assert holidays.add_business_days(hconn, "9999-12-30", 1)["result_date"] == "9999-12-31"
    assert holidays.add_business_days(hconn, "0001-01-02", -1)["result_date"] == "0001-01-01"
    assert holidays.add_business_days(hconn, "9999-12-31", 0)["result_date"] == "9999-12-31"
    assert holidays.next_business_day(hconn, "9999-12-30")["next_business_day"] == "9999-12-31"
    inclusive = holidays.next_business_day(hconn, "9999-12-31", inclusive=True)
    assert inclusive["next_business_day"] == "9999-12-31"
    with pytest.raises(ValidationError):
        holidays.add_business_days(hconn, "9999-12-31", 1)
    with pytest.raises(ValidationError):
        holidays.add_business_days(hconn, "0001-01-01", -1)
    with pytest.raises(ValidationError):
        holidays.next_business_day(hconn, "9999-12-31")


def test_add_business_days_through_dense_holiday_cluster(hconn: sqlite3.Connection) -> None:
    # Every weekday from 2027-01-01 to 2028-06-30 is a holiday: the
    # next business day after 2026-12-31 is over a year away, far
    # beyond any fixed look-ahead window around the start.
    cursor = date(2027, 1, 1)
    while cursor <= date(2028, 6, 30):
        if cursor.weekday() < 5:
            holidays.create_holiday(hconn, cursor.isoformat(), f"Closure {cursor.isoformat()}")
        cursor += timedelta(days=1)
    assert holidays.add_business_days(hconn, "2026-12-31", 1)["result_date"] == "2028-07-03"
    assert holidays.add_business_days(hconn, "2028-07-03", -1)["result_date"] == "2026-12-31"


def test_holiday_update_boundaries(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(
        hconn, "2027-05-01", "May Day", site_code="NORTH", recurring=True, note="north"
    )
    cleared = holidays.update_holiday(hconn, "2027-05-01", "May Day", site_code="NORTH", note="")
    assert cleared["changed"] == ["note"]
    assert cleared["note"] == ""
    unrecurring = holidays.update_holiday(
        hconn, "2027-05-01", "May Day", site_code="NORTH", recurring=False
    )
    assert unrecurring["changed"] == ["recurring"]
    assert holidays.list_holidays(hconn, year=2028, site_code="NORTH") == []
    renamed = holidays.update_holiday(
        hconn, "2027-05-01", "may day", site_code="NORTH", new_name="MAY DAY"
    )
    assert renamed["changed"] == ["name"]
    audits = _audit_count(hconn, "holiday")
    noop = holidays.update_holiday(
        hconn, "2027-05-01", "MAY DAY", site_code="north", new_name="MAY  DAY"
    )
    assert noop["changed"] == []
    assert _audit_count(hconn, "holiday") == audits
    holidays.create_holiday(hconn, "2027-05-01", "MAY DAY")  # global twin
    with pytest.raises(ConflictError, match="already has"):
        holidays.update_holiday(
            hconn, "2027-05-01", "MAY DAY", site_code="NORTH", new_site_code=None
        )
    with pytest.raises(NotFoundError, match="site"):
        holidays.update_holiday(
            hconn, "2027-05-01", "MAY DAY", site_code="NORTH", new_site_code="EAST"
        )
    with pytest.raises(ValidationError, match="actor"):
        holidays.update_holiday(
            hconn, "2027-05-01", "MAY DAY", site_code="NORTH", note="x", actor="bad\x01"
        )
    assert holidays.get_holiday(hconn, "2027-05-01", "MAY DAY", site_code="NORTH")["note"] == ""


def test_corrupt_stored_holidays_fail_closed(hconn: sqlite3.Connection) -> None:
    holidays.create_holiday(hconn, "2027-05-01", "May Day")
    hconn.execute("UPDATE holidays SET holiday_date = 'garbage'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidays.list_holidays(hconn)
    with pytest.raises(DatabaseError, match="incoherent"):
        holidays.is_business_day(hconn, "2027-05-01")
    with pytest.raises(DatabaseError, match="incoherent"):
        holidays.business_day_count(hconn, "2027-05-01", "2027-05-31")
    hconn.execute("UPDATE holidays SET holiday_date = '2027-05-01', name = 'May  Day'")
    hconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        holidays.list_holidays(hconn)


def test_seeded_business_day_model(hconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    holidays.create_holiday(hconn, "2026-01-01", "New Year", recurring=True)
    holidays.create_holiday(hconn, "2026-12-25", "Christmas Day", recurring=True)
    holidays.create_holiday(
        hconn, "2026-08-15", "North shutdown", site_code="NORTH", recurring=True
    )
    one_offs: set[date] = set()
    while len(one_offs) < 25:
        candidate = date(2027, 1, 1) + timedelta(days=rng.randrange(365))
        if candidate not in one_offs:
            one_offs.add(candidate)
            holidays.create_holiday(hconn, candidate.isoformat(), f"Closure {candidate}")

    def model_holidays(site: str | None) -> set[date]:
        found = set(one_offs)
        for year in range(2026, 2029):
            found |= {date(year, 1, 1), date(year, 12, 25)}
            if site == "NORTH":
                found.add(date(year, 8, 15))
        return found

    def model_is_business(day: date, site: str | None) -> bool:
        return day.weekday() < 5 and day not in model_holidays(site)

    for _ in range(30):
        site = rng.choice([None, "NORTH", "SOUTH"])
        start = date(2027, 1, 1) + timedelta(days=rng.randrange(300))
        end = start + timedelta(days=rng.randrange(0, 60))
        counted = holidays.business_day_count(
            hconn, start.isoformat(), end.isoformat(), site_code=site
        )
        days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        assert counted["business_days"] == sum(1 for day in days if model_is_business(day, site))
        assert counted["calendar_days"] == len(days)
        total = counted["weekend_days"] + counted["holiday_days"] + counted["business_days"]
        assert total == counted["calendar_days"]

    for _ in range(30):
        site = rng.choice([None, "NORTH", "SOUTH"])
        start = date(2027, 3, 1) + timedelta(days=rng.randrange(240))
        shift = rng.randrange(-30, 31)
        shifted = holidays.add_business_days(hconn, start.isoformat(), shift, site_code=site)
        result = date.fromisoformat(shifted["result_date"])
        if shift == 0:
            assert result == start
            continue
        assert model_is_business(result, site)
        # Brute-force stepping in the model lands on the same date,
        # and the inverse shift returns to a business start.
        step = 1 if shift > 0 else -1
        cursor, remaining = start, abs(shift)
        while remaining:
            cursor += timedelta(days=step)
            if model_is_business(cursor, site):
                remaining -= 1
        assert result == cursor
        if model_is_business(start, site):
            back = holidays.add_business_days(hconn, result.isoformat(), -shift, site_code=site)
            assert back["result_date"] == start.isoformat()
