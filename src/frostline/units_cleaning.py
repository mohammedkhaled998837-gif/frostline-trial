"""Dimension vocabulary, field cleaning, and factor parsing for units.

Split from :mod:`frostline.units_common` for size and re-exported
there, so existing imports keep working. The shapes every entry
point must agree on live here once: the dimension vocabulary and
its base codes, how a code, name, factor, or free-text field is
cleaned before it is stored, and how an operator-typed factor
parses into an exact rational.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from frostline.errors import ValidationError
from frostline.validation import actor_name, refuse_hostile_text

DIMENSIONS = ("mass", "volume", "count")
# The anchor unit of each dimension; its factor is 1 by definition
# and no other dimension may claim its code.
BASE_CODES = {"mass": "kg", "volume": "L", "count": "ea"}
STATUSES = ("active", "retired")
MAX_FACTOR_PART = 10**15
CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9._/-]{0,15}")


def refuse_hostile(value: str, *, field: str) -> None:
    # Bidi overrides and invisible characters can make one code or
    # name render as another; they are never legitimate here.
    refuse_hostile_text(value, field=field, refuse_invisible=True)


def clean_actor(actor: str | None) -> str:
    """The recorded actor, judged before any mutation or no-op."""
    if actor is not None:
        if not isinstance(actor, str):
            raise ValidationError(f"actor must be text, got {actor!r}")
        refuse_hostile(actor, field="actor")
    return actor_name(actor)


def clean_code(value: str) -> str:
    if not isinstance(value, str) or not value.strip().isascii():
        raise ValidationError(f"unit code must be ASCII text like 'kg' or 'lb', got {value!r}")
    cleaned = value.strip()
    if not CODE_RE.fullmatch(cleaned):
        raise ValidationError(
            "unit code must be 1-16 characters starting with a letter, "
            f"then letters, digits, '.', '_', '-' or '/', got {value!r}"
        )
    return cleaned


def clean_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"unit name must be text, got {value!r}")
    refuse_hostile(value, field="unit name")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > 80:
        raise ValidationError("unit name must be 1-80 characters")
    return cleaned


def clean_text(value: str | None, *, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    refuse_hostile(value, field=field)
    cleaned = value.strip()
    if len(cleaned) > 500:
        raise ValidationError(f"{field} must be at most 500 characters")
    return cleaned


def clean_factor(factor_num: int, factor_den: int) -> tuple[int, int]:
    for field, part in (("factor numerator", factor_num), ("factor denominator", factor_den)):
        if isinstance(part, bool) or not isinstance(part, int):
            raise ValidationError(f"{field} must be a whole number, got {part!r}")
        if part <= 0 or part > MAX_FACTOR_PART:
            raise ValidationError(f"{field} must be between 1 and {MAX_FACTOR_PART}, got {part}")
    divisor = math.gcd(factor_num, factor_den)
    num, den = factor_num // divisor, factor_den // divisor
    ratio = Fraction(num, den)
    if ratio < Fraction(1, MAX_FACTOR_PART) or ratio > MAX_FACTOR_PART:
        raise ValidationError(
            f"factor {num}/{den} is outside the plausible range "
            f"1/{MAX_FACTOR_PART} to {MAX_FACTOR_PART} base units"
        )
    return num, den


def parse_factor(text: str) -> tuple[int, int]:
    """Parse an operator-typed factor into a reduced rational.

    Accepts a fraction (``1/1000``) or an exact decimal
    (``0.45359237``); both are exact, neither passes through a float.
    """
    if not isinstance(text, str):
        raise ValidationError(f"factor must be text like '1/1000' or '0.001', got {text!r}")
    cleaned = text.strip()
    # int() and Decimal() both accept non-ASCII digits; a factor is
    # typed with ASCII digits only, like every other exact number.
    if not cleaned or "_" in cleaned or not cleaned.isascii():
        raise ValidationError(f"factor must be like '1/1000' or '0.001', got {text!r}")
    refuse_hostile(cleaned, field="factor")
    if "/" in cleaned:
        parts = cleaned.split("/")
        if len(parts) != 2:
            raise ValidationError(f"factor must be like '1/1000' or '0.001', got {text!r}")
        try:
            num, den = int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            raise ValidationError(
                f"factor must be like '1/1000' or '0.001', got {text!r}"
            ) from None
        return clean_factor(num, den)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValidationError(f"factor must be like '1/1000' or '0.001', got {text!r}") from None
    if not value.is_finite() or value <= 0 or abs(value.adjusted()) > 15:
        raise ValidationError(f"factor must be a positive exact number, got {text!r}")
    exact = Fraction(value)
    return clean_factor(exact.numerator, exact.denominator)


def check_reserved(code: str, dimension: str, num: int, den: int) -> None:
    for base_dimension, base_code in BASE_CODES.items():
        if code.lower() != base_code.lower():
            continue
        if dimension != base_dimension:
            raise ValidationError(
                f"{base_code} is the {base_dimension} base code; it cannot measure {dimension}"
            )
        if (num, den) != (1, 1):
            raise ValidationError(
                f"the {dimension} base unit {base_code} has factor 1 by definition"
            )
