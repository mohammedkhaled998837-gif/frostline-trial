"""Service tests for the units-of-measure registry."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from decimal import Decimal

import pytest

from frostline import units
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.units_schema import apply_units_schema


@pytest.fixture()
def uconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_units_schema(conn)
    yield conn


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS units_of_measure")
    conn.commit()
    with pytest.raises(DatabaseError, match="unit tables are missing"):
        units.create_unit(conn, "kg", "kilogram", "mass")
    apply_units_schema(conn)
    apply_units_schema(conn)  # second apply is a no-op
    assert units.create_unit(conn, "kg", "kilogram", "mass")["is_base"] is True


def test_seed_installs_standard_units_idempotently(uconn: sqlite3.Connection) -> None:
    seeded = units.seed_standard_units(uconn, actor="ops")
    assert seeded["existing"] == []
    assert set(seeded["created"]) == {code for code, *_ in units.STANDARD_UNITS}
    again = units.seed_standard_units(uconn, actor="ops")
    assert again["created"] == []
    assert set(again["existing"]) == set(seeded["created"])
    pound = units.get_unit(uconn, "LB")
    assert pound["code"] == "lb"
    assert pound["factor"] == "45359237/100000000"
    assert pound["factor_decimal"] == "0.45359237"
    assert pound["is_base"] is False
    assert units.get_unit(uconn, "l")["code"] == "L"
    audit = uconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'unit' ORDER BY id"
    ).fetchall()
    assert [entry["action"] for entry in audit] == ["unit.seeded"]


def test_seed_conflict_aborts_without_partial_seed(uconn: sqlite3.Connection) -> None:
    units.create_unit(uconn, "lb", "house pound", "mass", factor_num=1, factor_den=2)
    with pytest.raises(ConflictError, match="different definition: lb"):
        units.seed_standard_units(uconn)
    assert units.list_units(uconn, limit=200)[0]["code"] == "lb"
    assert len(units.list_units(uconn, limit=200)) == 1


def test_create_canonicalises_and_audits(uconn: sqlite3.Connection) -> None:
    created = units.create_unit(
        uconn,
        " case24 ",
        "case  of 24",
        "COUNT",
        factor_num=48,
        factor_den=2,
        description="supplier case",
        actor="ops",
    )
    assert created["code"] == "case24"
    assert created["name"] == "case of 24"
    assert created["dimension"] == "count"
    assert (created["factor_num"], created["factor_den"]) == (24, 1)
    assert created["factor"] == "24"
    assert created["factor_decimal"] == "24"
    assert created["created_by"] == "ops"
    assert units.get_unit(uconn, "CASE24")["id"] == created["id"]
    audit = uconn.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'unit'"
    ).fetchall()
    assert [(entry["action"], entry["entity_id"]) for entry in audit] == [
        ("unit.created", "case24")
    ]
    with pytest.raises(ConflictError, match="already exists"):
        units.create_unit(uconn, "Case24", "another case", "count", factor_num=24)


def test_create_validation(uconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="dimension must be one of"):
        units.create_unit(uconn, "m", "metre", "length")
    for bad_code in ("", "  ", "1kg", "k g", "\u212ag", "x" * 17, "k\ng"):
        with pytest.raises(ValidationError, match="unit code"):
            units.create_unit(uconn, bad_code, "bad", "mass")
    for num, den in ((0, 1), (1, 0), (-1, 2), (True, 1), (1.5, 1), (10**16, 1)):
        with pytest.raises(ValidationError, match="factor"):
            units.create_unit(
                uconn,
                "bad",
                "bad",
                "mass",
                factor_num=num,
                factor_den=den,  # type: ignore[arg-type]
            )
    with pytest.raises(ValidationError, match="base code"):
        units.create_unit(uconn, "kg", "kilogram of milk", "volume")
    with pytest.raises(ValidationError, match="factor 1 by definition"):
        units.create_unit(uconn, "kg", "heavy kilogram", "mass", factor_num=2)
    with pytest.raises(ValidationError, match="unit name"):
        units.create_unit(uconn, "bad", "  ", "mass")
    assert units.list_units(uconn) == []


def test_parse_factor_exact_forms() -> None:
    assert units.parse_factor("1/1000") == (1, 1000)
    assert units.parse_factor(" 48 / 2 ") == (24, 1)
    assert units.parse_factor("0.45359237") == (45359237, 100000000)
    assert units.parse_factor("2.5") == (5, 2)
    assert units.parse_factor("1e3") == (1000, 1)
    for bad in ("", "abc", "1/0", "0", "-2", "1/2/3", "NaN", "Infinity", "1_000", "1e999"):
        with pytest.raises(ValidationError, match="factor"):
            units.parse_factor(bad)


def test_convert_exact_and_rounded(uconn: sqlite3.Connection) -> None:
    units.seed_standard_units(uconn)
    converted = units.convert(uconn, "2.5", "lb", "kg")
    assert converted == {
        "quantity": "2.5",
        "from_unit": "lb",
        "to_unit": "kg",
        "dimension": "mass",
        "result": "1.133981",
        "result_exact": "45359237/40000000",
        "places": 6,
    }
    assert units.convert(uconn, 1, "gal", "ml")["result"] == "3785.411784"
    assert units.convert(uconn, Decimal(3), "dz", "ea", places=0)["result"] == "36"
    assert units.convert(uconn, 1, "kg", "lb")["result"] == "2.204623"
    # Half-up, away from zero, and never a negative zero.
    assert units.convert(uconn, 1, "ea", "pair", places=0)["result"] == "1"
    assert units.convert(uconn, "-1", "ea", "pair", places=0)["result"] == "-1"
    zero = units.convert(uconn, "-0.00", "kg", "g")
    assert zero["quantity"] == "0"
    assert zero["result"] == "0.000000"
    assert zero["result_exact"] == "0"


def test_convert_refusals(uconn: sqlite3.Connection) -> None:
    units.seed_standard_units(uconn)
    with pytest.raises(ValidationError, match=r"cannot convert mass .* to volume"):
        units.convert(uconn, 1, "kg", "L")
    with pytest.raises(NotFoundError, match="unit not found"):
        units.convert(uconn, 1, "kg", "stone")
    for bad_quantity in (0.5, "abc", "NaN", "", True, "1_000"):
        with pytest.raises(ValidationError, match="quantity"):
            units.convert(uconn, bad_quantity, "kg", "g")  # type: ignore[arg-type]
    for bad_places in (-1, 13, 1.5, True):
        with pytest.raises(ValidationError, match="places"):
            units.convert(uconn, 1, "kg", "g", places=bad_places)  # type: ignore[arg-type]


def test_list_order_filters_and_retired_visibility(uconn: sqlite3.Connection) -> None:
    units.seed_standard_units(uconn)
    mass = units.list_units(uconn, dimension="mass")
    assert [entry["code"] for entry in mass] == ["mg", "g", "oz", "lb", "kg", "t"]
    units.retire_unit(uconn, "oz", reason="not used")
    assert "oz" not in [entry["code"] for entry in units.list_units(uconn, dimension="mass")]
    with_retired = units.list_units(uconn, dimension="mass", include_retired=True)
    assert [entry["code"] for entry in with_retired] == ["mg", "g", "oz", "lb", "kg", "t"]
    page = units.list_units(uconn, limit=2, offset=2)
    assert len(page) == 2
    with pytest.raises(ValidationError, match="limit"):
        units.list_units(uconn, limit=0)


def test_update_name_description_and_noop(uconn: sqlite3.Connection) -> None:
    units.create_unit(uconn, "tote", "tote", "volume", factor_num=600)
    noop = units.update_unit(uconn, "tote", name="tote")
    assert noop["changed"] == []
    updated = units.update_unit(
        uconn, "TOTE", name="600 litre tote", description="IBC", actor="ops"
    )
    assert updated["changed"] == ["name", "description"]
    assert updated["factor"] == "600"
    actions = [
        entry["action"]
        for entry in uconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'unit' ORDER BY id"
        ).fetchall()
    ]
    assert actions == ["unit.created", "unit.updated"]


def test_retire_reactivate_and_base_guard(uconn: sqlite3.Connection) -> None:
    units.seed_standard_units(uconn)
    with pytest.raises(StateError, match="base unit and cannot be retired"):
        units.retire_unit(uconn, "kg")
    retired = units.retire_unit(uconn, "lb", reason="metric only", actor="ops")
    assert retired["changed"] == ["status"]
    assert retired["status"] == "retired"
    assert retired["retired_reason"] == "metric only"
    assert units.retire_unit(uconn, "lb")["changed"] == []
    with pytest.raises(StateError, match="retired and cannot be used"):
        units.convert(uconn, 1, "lb", "kg")
    with pytest.raises(ConflictError, match="reactivate it instead"):
        units.create_unit(uconn, "lb", "pound again", "mass")
    back = units.reactivate_unit(uconn, "lb")
    assert back["changed"] == ["status"]
    assert back["retired_at"] == ""
    assert units.reactivate_unit(uconn, "lb")["changed"] == []
    assert units.convert(uconn, 1, "lb", "kg")["result"] == "0.453592"


def test_corrupt_stored_unit_fails_closed(uconn: sqlite3.Connection) -> None:
    units.seed_standard_units(uconn)
    uconn.execute("UPDATE units_of_measure SET factor_num = 2, factor_den = 2 WHERE code = 'g'")
    uconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        units.get_unit(uconn, "g")
    uconn.execute("UPDATE units_of_measure SET factor_num = 1, factor_den = 1000 WHERE code = 'g'")
    # The base unit quietly redefined: no CHECK constraint can see
    # that kg must keep factor 1, so presentation must refuse it.
    uconn.execute("UPDATE units_of_measure SET factor_num = 2 WHERE code = 'kg'")
    uconn.commit()
    with pytest.raises(DatabaseError, match="incoherent"):
        units.get_unit(uconn, "kg")
