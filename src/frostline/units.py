"""Units of measure: an exact-factor registry and conversion.

Stock arrives in cases, dozen, pounds, and gallons, and is counted
in eaches, kilograms, and litres, so the warehouse keeps one
registry of what each unit code means. A unit belongs to a
dimension -- mass, volume, or count -- and carries its exact size
relative to that dimension's base unit (kilogram, litre, each) as a
reduced rational: one pound is 45359237/100000000 kilograms by
definition, and storing that fraction keeps every conversion exact
until presentation, where the result is a ``Decimal`` rounded
half-up beside the exact fraction. Nothing converts through a float.

Code, dimension, and factor are immutable once created -- redefining
``lb`` would change what every quantity recorded in pounds means --
so corrections create a new code and retire the old one. Retired
units stay readable but refuse new conversions, codes are never
recycled, and a dimension's base unit cannot be retired.
:func:`seed_standard_units` installs the standard units
idempotently; every mutation is audited with its change. Cleaning,
factor parsing, and row presentation live in
:mod:`frostline.units_common`.
"""

from __future__ import annotations

import sqlite3
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.units_common import (
    BASE_CODES,
    DIMENSIONS,
    check_reserved,
    clean_actor,
    clean_code,
    clean_factor,
    clean_name,
    clean_text,
    parse_factor,
    present_unit,
    refuse_hostile,
)
from frostline.units_schema import require_units_schema
from frostline.validation import require_choice, require_pagination, where_clause

MAX_QUANTITY = Decimal(10) ** 15
_SELECT = "SELECT * FROM units_of_measure"
_audit = audit.entity_recorder("unit", "unit")

# code, name, dimension, factor numerator, factor denominator.
# Imperial factors are the exact international definitions.
STANDARD_UNITS: tuple[tuple[str, str, str, int, int], ...] = (
    ("mg", "milligram", "mass", 1, 1_000_000),
    ("g", "gram", "mass", 1, 1_000),
    ("kg", "kilogram", "mass", 1, 1),
    ("t", "tonne", "mass", 1_000, 1),
    ("oz", "ounce", "mass", 45_359_237, 1_600_000_000),
    ("lb", "pound", "mass", 45_359_237, 100_000_000),
    ("ml", "millilitre", "volume", 1, 1_000),
    ("cl", "centilitre", "volume", 1, 100),
    ("L", "litre", "volume", 1, 1),
    ("floz", "fluid ounce (US)", "volume", 473_176_473, 16_000_000_000),
    ("gal", "gallon (US)", "volume", 473_176_473, 125_000_000),
    ("ea", "each", "count", 1, 1),
    ("pair", "pair", "count", 2, 1),
    ("dz", "dozen", "count", 12, 1),
    ("gross", "gross", "count", 144, 1),
)

__all__ = [
    "BASE_CODES",
    "DIMENSIONS",
    "STANDARD_UNITS",
    "convert",
    "create_unit",
    "get_unit",
    "list_units",
    "parse_factor",
    "reactivate_unit",
    "retire_unit",
    "seed_standard_units",
    "update_unit",
]


def _unit_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    row = fetch_one(conn, f"{_SELECT} WHERE code = ? COLLATE NOCASE", (code,))
    if row is None:
        raise NotFoundError("unit", code)
    return row


def _insert_unit(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    dimension: str,
    num: int,
    den: int,
    description: str,
    actor: str,
) -> None:
    stamp = now_ts()
    conn.execute(
        "INSERT INTO units_of_measure (code, name, dimension, factor_num, factor_den, "
        "description, created_at, created_by, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            code,
            name,
            dimension,
            num,
            den,
            description,
            stamp,
            actor,
            stamp,
            actor,
        ),
    )


def create_unit(
    conn: sqlite3.Connection,
    code: str,
    name: str,
    dimension: str,
    *,
    factor_num: int = 1,
    factor_den: int = 1,
    description: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a unit: one ``code`` equals factor_num/factor_den base units."""
    require_units_schema(conn)
    cleaned_code = clean_code(code)
    cleaned_name = clean_name(name)
    cleaned_dimension = require_choice(dimension, DIMENSIONS, field="dimension")
    num, den = clean_factor(factor_num, factor_den)
    check_reserved(cleaned_code, cleaned_dimension, num, den)
    cleaned_description = clean_text(description, field="description")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT code, status FROM units_of_measure WHERE code = ? COLLATE NOCASE",
            (cleaned_code,),
        )
        if clash is not None:
            hint = " (retired; reactivate it instead)" if clash["status"] == "retired" else ""
            raise ConflictError(f"unit code {clash['code']!r} already exists{hint}")
        _insert_unit(
            conn,
            code=cleaned_code,
            name=cleaned_name,
            dimension=cleaned_dimension,
            num=num,
            den=den,
            description=cleaned_description,
            actor=cleaned_actor,
        )
        detail = {"dimension": cleaned_dimension, "factor": f"{num}/{den}"}
        _audit(conn, cleaned_actor, "created", cleaned_code, detail)
        row = _unit_row(conn, cleaned_code)
    return present_unit(row)


def seed_standard_units(conn: sqlite3.Connection, *, actor: str | None = None) -> dict[str, Any]:
    """Install the standard metric/imperial units that are missing.

    Idempotent: units already registered with the standard definition
    are left alone (retired ones stay retired). A code registered
    with a different dimension or factor aborts the whole seed.
    """
    require_units_schema(conn)
    cleaned_actor = clean_actor(actor)
    created: list[str] = []
    existing: list[str] = []
    conflicts: list[str] = []
    with transaction(conn):
        for code, name, dimension, num, den in STANDARD_UNITS:
            row = fetch_one(conn, f"{_SELECT} WHERE code = ? COLLATE NOCASE", (code,))
            if row is None:
                _insert_unit(
                    conn,
                    code=code,
                    name=name,
                    dimension=dimension,
                    num=num,
                    den=den,
                    description="",
                    actor=cleaned_actor,
                )
                created.append(code)
                continue
            presented = present_unit(row)
            if presented["dimension"] != dimension or (
                presented["factor_num"],
                presented["factor_den"],
            ) != (num, den):
                conflicts.append(code)
            else:
                existing.append(code)
        if conflicts:
            raise ConflictError(
                "standard units already registered with a different definition: "
                + ", ".join(conflicts)
            )
        if created:
            _audit(conn, cleaned_actor, "seeded", "", {"created": created})
    return {"created": created, "existing": existing}


def get_unit(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """One unit by code, case-insensitively."""
    require_units_schema(conn)
    return present_unit(_unit_row(conn, clean_code(code)))


def list_units(
    conn: sqlite3.Connection,
    *,
    dimension: str | None = None,
    include_retired: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Units by dimension, smallest factor first; retired hidden by default."""
    require_units_schema(conn)
    require_pagination(limit, offset)
    if not isinstance(include_retired, bool):
        raise ValidationError(f"include_retired must be true or false, got {include_retired!r}")
    clauses: list[str] = []
    params: list[object] = []
    if dimension is not None:
        clauses.append("dimension = ?")
        params.append(require_choice(dimension, DIMENSIONS, field="dimension"))
    if not include_retired:
        clauses.append("status = 'active'")
    rows = fetch_all(conn, f"{_SELECT} {where_clause(clauses)}", tuple(params))
    presented = [present_unit(row) for row in rows]
    # Exact rational ordering: distinct factors can differ by far
    # less than float precision, so a REAL cast would tie them.
    presented.sort(
        key=lambda entry: (
            entry["dimension"],
            Fraction(entry["factor_num"], entry["factor_den"]),
            entry["code"].lower(),
        )
    )
    return presented[offset : offset + limit]


def update_unit(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    description: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit a unit's name or description; code, dimension, factor are fixed."""
    require_units_schema(conn)
    cleaned_code = clean_code(code)
    cleaned_name = clean_name(name) if name is not None else None
    cleaned_description = (
        clean_text(description, field="description") if description is not None else None
    )
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        presented = present_unit(_unit_row(conn, cleaned_code))
        final_name = cleaned_name if cleaned_name is not None else presented["name"]
        final_description = (
            cleaned_description if cleaned_description is not None else presented["description"]
        )
        pairs = (
            ("name", presented["name"], final_name),
            ("description", presented["description"], final_description),
        )
        changed = [field for field, before, after in pairs if before != after]
        if not changed:
            return {**presented, "changed": []}
        conn.execute(
            "UPDATE units_of_measure SET name = ?, description = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (final_name, final_description, now_ts(), cleaned_actor, presented["id"]),
        )
        _audit(conn, cleaned_actor, "updated", presented["code"], {"changed": changed})
        updated = _unit_row(conn, cleaned_code)
    return {**present_unit(updated), "changed": changed}


def retire_unit(
    conn: sqlite3.Connection, code: str, *, reason: str = "", actor: str | None = None
) -> dict[str, Any]:
    """Retire a unit: readable forever, refused for new conversions."""
    require_units_schema(conn)
    cleaned_code = clean_code(code)
    cleaned_reason = clean_text(reason, field="reason")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        presented = present_unit(_unit_row(conn, cleaned_code))
        if presented["status"] == "retired":
            return {**presented, "changed": []}
        if presented["code"].lower() == BASE_CODES[presented["dimension"]].lower():
            raise StateError(
                f"{presented['code']} is the {presented['dimension']} base unit "
                "and cannot be retired"
            )
        stamp = now_ts()
        conn.execute(
            "UPDATE units_of_measure SET status = 'retired', retired_at = ?, "
            "retired_reason = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (stamp, cleaned_reason, stamp, cleaned_actor, presented["id"]),
        )
        _audit(conn, cleaned_actor, "retired", presented["code"], {"reason": cleaned_reason})
        updated = _unit_row(conn, cleaned_code)
    return {**present_unit(updated), "changed": ["status"]}


def reactivate_unit(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Bring a retired unit back into use (idempotent)."""
    require_units_schema(conn)
    cleaned_code = clean_code(code)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        presented = present_unit(_unit_row(conn, cleaned_code))
        if presented["status"] == "active":
            return {**presented, "changed": []}
        conn.execute(
            "UPDATE units_of_measure SET status = 'active', retired_at = '', "
            "retired_reason = '', updated_at = ?, updated_by = ? WHERE id = ?",
            (now_ts(), cleaned_actor, presented["id"]),
        )
        _audit(conn, cleaned_actor, "reactivated", presented["code"], {})
        updated = _unit_row(conn, cleaned_code)
    return {**present_unit(updated), "changed": ["status"]}


def _stripped(quantity: Decimal) -> Decimal:
    """The quantity with insignificant trailing zeros removed, exactly.

    ``Decimal.normalize`` rounds to the context precision, which
    would silently drop digits from a long quantity; stripping the
    tuple by hand never does.
    """
    sign, digit_tuple, raw_exponent = quantity.as_tuple()
    digits = list(digit_tuple)
    exponent = raw_exponent if isinstance(raw_exponent, int) else 0
    while exponent < 0 and digits and digits[-1] == 0:
        digits.pop()
        exponent += 1
    if not digits:
        return Decimal(0)
    return Decimal((sign, tuple(digits), exponent))


def _clean_quantity(value: Decimal | int | str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise ValidationError(f"quantity must be an exact decimal, got {value!r}")
    if isinstance(value, int):
        quantity = Decimal(value)
    elif isinstance(value, Decimal):
        quantity = value
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or "_" in cleaned or not cleaned.isascii():
            raise ValidationError(f"quantity must be an exact decimal, got {value!r}")
        refuse_hostile(cleaned, field="quantity")
        try:
            quantity = Decimal(cleaned)
        except InvalidOperation:
            raise ValidationError(f"quantity must be an exact decimal, got {value!r}") from None
    else:
        raise ValidationError(f"quantity must be an exact decimal, got {value!r}")
    if not quantity.is_finite() or abs(quantity) > MAX_QUANTITY:
        raise ValidationError(f"quantity must be finite and at most {MAX_QUANTITY}, got {value!r}")
    if _stripped(quantity).as_tuple().exponent < -18:  # type: ignore[operator]
        raise ValidationError(f"quantity supports at most 18 decimal places, got {value!r}")
    return Decimal(0) if quantity == 0 else quantity


def convert(
    conn: sqlite3.Connection,
    quantity: Decimal | int | str,
    from_code: str,
    to_code: str,
    *,
    places: int = 6,
) -> dict[str, Any]:
    """Convert a quantity between two active units of one dimension.

    Exact rational arithmetic; ``result`` is the Decimal rounded
    half-up to ``places`` places, ``result_exact`` the unrounded
    fraction, so rounding is visible rather than baked in.
    """
    require_units_schema(conn)
    cleaned_quantity = _clean_quantity(quantity)
    if isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= 12:
        raise ValidationError(f"places must be a whole number between 0 and 12, got {places!r}")
    source = present_unit(_unit_row(conn, clean_code(from_code)))
    target = present_unit(_unit_row(conn, clean_code(to_code)))
    if source["dimension"] != target["dimension"]:
        raise ValidationError(
            f"cannot convert {source['dimension']} ({source['code']}) "
            f"to {target['dimension']} ({target['code']})"
        )
    for unit in (source, target):
        if unit["status"] == "retired":
            raise StateError(f"unit {unit['code']} is retired and cannot be used for conversion")
    exact = (
        Fraction(cleaned_quantity)
        * Fraction(source["factor_num"], source["factor_den"])
        / Fraction(target["factor_num"], target["factor_den"])
    )
    with localcontext() as context:
        context.prec = 60
        rounded = (Decimal(exact.numerator) / Decimal(exact.denominator)).quantize(
            Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP
        )
    if rounded == 0:
        rounded = abs(rounded)
    return {
        "quantity": format(_stripped(cleaned_quantity), "f"),
        "from_unit": source["code"],
        "to_unit": target["code"],
        "dimension": source["dimension"],
        "result": format(rounded, "f"),
        "result_exact": (
            str(exact.numerator)
            if exact.denominator == 1
            else f"{exact.numerator}/{exact.denominator}"
        ),
        "places": places,
    }
