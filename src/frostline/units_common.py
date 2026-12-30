"""Shared vocabulary, cleaning, and presentation for units.

The registry service in :mod:`frostline.units` owns the mutations;
the shapes every entry point must agree on live here once: the
dimension vocabulary and its base codes, how a code, name, factor,
or free-text field is cleaned before it is stored, how an
operator-typed factor parses into an exact rational, and how a
stored row is judged and presented. Presentation fails closed: a
row whose stored factor is unreduced, whose dimension or status is
unknown, or which quietly redefines a base unit raises a typed
:class:`DatabaseError` instead of converting with corrupt data.
"""

from __future__ import annotations

import math
import sqlite3
from decimal import Decimal, localcontext
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.timeutil import normalize_ts


def _factor_decimal(num: int, den: int) -> str:
    with localcontext() as context:
        context.prec = 15
        value = (Decimal(num) / Decimal(den)).normalize()
    return format(value, "f")


def _judge_stamps(row: sqlite3.Row) -> str | None:
    """A reason the row's stamps/actors are incoherent, if any."""
    try:
        for field in ("created_by", "updated_by"):
            if not row[field] or clean_actor(row[field]) != row[field]:
                return f"stored {field} {row[field]!r} is not canonical"
        stamps = {}
        for field in ("created_at", "updated_at", "retired_at"):
            value = row[field]
            if field == "retired_at" and not value:
                continue
            if not isinstance(value, str) or normalize_ts(value, field=field) != value:
                return f"stored {field} {value!r} is not a canonical timestamp"
            stamps[field] = value
    except ValidationError as exc:
        return str(exc)
    if stamps["updated_at"] < stamps["created_at"]:
        return "updated_at is before created_at"
    if "retired_at" in stamps and stamps["retired_at"] < stamps["created_at"]:
        return "retired_at is before created_at"
    return None


def _judge_text(row: sqlite3.Row, incoherent: Any) -> None:
    """Stored name, description, and retired reason in canonical form."""
    try:
        if clean_name(row["name"]) != row["name"]:
            raise incoherent(f"stored name {row['name']!r} is not canonical")
        if clean_text(row["description"], field="description") != row["description"]:
            raise incoherent("stored description is not canonical")
        if clean_text(row["retired_reason"], field="reason") != row["retired_reason"]:
            raise incoherent("stored retired reason is not canonical")
    except ValidationError as exc:
        raise incoherent(str(exc)) from None


def present_unit(row: sqlite3.Row) -> dict[str, Any]:
    code = row["code"]
    dimension = row["dimension"]
    status = row["status"]
    num, den = row["factor_num"], row["factor_den"]

    def incoherent(reason: str) -> DatabaseError:
        return DatabaseError(f"unit {code!r} is incoherent: {reason}")

    if not isinstance(code, str) or not code.isascii() or not CODE_RE.fullmatch(code):
        raise incoherent(f"stored code {code!r} is not canonical")
    _judge_text(row, incoherent)
    stamp_problem = _judge_stamps(row)
    if stamp_problem:
        raise incoherent(stamp_problem)
    if dimension not in DIMENSIONS:
        raise incoherent(f"stored dimension {dimension!r} is unknown")
    if status not in STATUSES:
        raise incoherent(f"stored status {status!r} is unknown")
    if type(num) is not int or type(den) is not int or num <= 0 or den <= 0:
        raise incoherent(f"stored factor {num!r}/{den!r} is not a positive rational")
    if num > MAX_FACTOR_PART or den > MAX_FACTOR_PART or math.gcd(num, den) != 1:
        raise incoherent(f"stored factor {num}/{den} is not reduced or is implausibly large")
    for base_dimension, base_code in BASE_CODES.items():
        if code.lower() == base_code.lower() and (
            dimension != base_dimension or (num, den) != (1, 1)
        ):
            raise incoherent(f"{base_code} is the {base_dimension} base unit with factor 1")
    if (status == "retired") != bool(row["retired_at"]):
        raise incoherent("retired status and retired_at disagree")
    if status == "active" and row["retired_reason"]:
        raise incoherent("active unit carries a retired reason")
    return {
        "id": int(row["id"]),
        "code": code,
        "name": str(row["name"]),
        "dimension": dimension,
        "factor_num": num,
        "factor_den": den,
        "factor": str(num) if den == 1 else f"{num}/{den}",
        "factor_decimal": _factor_decimal(num, den),
        # Only the dimension's anchor code is the base unit; another
        # code with factor 1 is an alias, not a second base.
        "is_base": code.lower() == BASE_CODES[dimension].lower(),
        "status": status,
        "description": str(row["description"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
        "retired_at": str(row["retired_at"]),
        "retired_reason": str(row["retired_reason"]),
    }


# Vocabulary, cleaning, and factor parsing live in
# ``units_cleaning`` (split for size); re-exported here so existing
# ``units_common`` imports work.
from frostline.units_cleaning import BASE_CODES as BASE_CODES  # noqa: E402, PLC0414
from frostline.units_cleaning import CODE_RE as CODE_RE  # noqa: E402, PLC0414
from frostline.units_cleaning import DIMENSIONS as DIMENSIONS  # noqa: E402, PLC0414
from frostline.units_cleaning import MAX_FACTOR_PART as MAX_FACTOR_PART  # noqa: E402, PLC0414
from frostline.units_cleaning import STATUSES as STATUSES  # noqa: E402, PLC0414
from frostline.units_cleaning import check_reserved as check_reserved  # noqa: E402, PLC0414
from frostline.units_cleaning import clean_actor as clean_actor  # noqa: E402, PLC0414
from frostline.units_cleaning import clean_code as clean_code  # noqa: E402, PLC0414
from frostline.units_cleaning import clean_factor as clean_factor  # noqa: E402, PLC0414
from frostline.units_cleaning import clean_name as clean_name  # noqa: E402, PLC0414
from frostline.units_cleaning import clean_text as clean_text  # noqa: E402, PLC0414
from frostline.units_cleaning import parse_factor as parse_factor  # noqa: E402, PLC0414
from frostline.units_cleaning import refuse_hostile as refuse_hostile  # noqa: E402, PLC0414
