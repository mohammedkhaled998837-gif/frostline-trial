"""Cleaning, exact-decimal parsing, and presentation for FX history.

Split from ``fxhistory`` so the service module stays focused on
recording and lookup. Everything here judges values at the boundary:
currency codes are three-letter ISO codes, rates and amounts are
exact decimals (floats are refused, never rounded), free text
refuses control and bidi characters, and a stored row is presented
only after its whole shape is re-judged fail-closed.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from decimal import Decimal
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import actor_name, optional_text, require_code, require_date
from frostline.validation import refuse_folding_lookalikes as _refuse_folding
from frostline.validation import refuse_hostile_text as _shared_refuse_hostile

MAX_SOURCE, MAX_NOTE = 120, 500
MAX_RATE = Decimal(10**12)
MAX_RATE_PLACES = 12
MAX_AMOUNT = Decimal(10**15)
MAX_AMOUNT_PLACES = 6
_CODE_RE = re.compile(r"^[A-Z]{3}$")
_RATE_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_AMOUNT_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def refuse_hostile(value: str, *, field: str) -> None:
    # Source, note, and actor are provenance text: invisible padding
    # (soft hyphen, word joiner, zero-width) spoofs what they say
    # just as bidi overrides and C0/C1 controls do.
    _shared_refuse_hostile(value, field=field, refuse_invisible=True)


def clean_code(value: str, *, field: str) -> str:
    code = require_code(value, field=field)
    if not _CODE_RE.match(code):
        raise ValidationError(f"{field} must be a three-letter ISO code, got {value!r}")
    return code


def clean_pair(base_currency: str, quote_currency: str) -> tuple[str, str]:
    base = clean_code(base_currency, field="base currency")
    quote = clean_code(quote_currency, field="quote currency")
    if base == quote:
        raise ValidationError(
            f"FX reference pair needs two different currencies, got {base}/{quote}"
        )
    return base, quote


def clean_source(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"rate source must be text, got {value!r}")
    # Length is judged on the collapsed text that will be stored.
    cleaned = " ".join(value.split()) if value is not None else ""
    if len(cleaned) > MAX_SOURCE:
        raise ValidationError(f"rate source must be at most {MAX_SOURCE} characters")
    refuse_hostile(cleaned, field="rate source")
    # The source is filtered case-insensitively, so a lookalike that
    # folds onto ASCII (the Kelvin sign onto K) would shadow the
    # real provenance while looking identical.
    _refuse_folding(cleaned, field="rate source")
    return cleaned


def clean_note(value: str | None) -> str:
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"rate note must be text, got {value!r}")
    cleaned = optional_text(value, field="rate note", max_length=MAX_NOTE)
    refuse_hostile(cleaned, field="rate note")
    return cleaned


def clean_actor(actor: str | None) -> str:
    if actor is not None:
        if not isinstance(actor, str):
            raise ValidationError(f"actor must be text, got {actor!r}")
        refuse_hostile(actor, field="actor")
    cleaned = actor_name(actor)
    _refuse_folding(cleaned, field="actor")
    return cleaned


def canonical_decimal(value: Decimal) -> str:
    """Canonical decimal text: no exponent, no trailing zeros, no -0.

    Trailing zeros are stripped from the digit tuple directly:
    ``normalize()`` rounds to the ambient context precision, which
    would silently drop digits from a long exact product.
    """
    if value == 0:
        return "0"
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # finite values only reach here
        raise ValidationError(f"decimal value must be finite, got {value!r}")
    trimmed = list(digits)
    while trimmed[-1] == 0:
        trimmed.pop()
        exponent += 1
    return format(Decimal((sign, tuple(trimmed), exponent)), "f")


def _decimal_places(value: Decimal) -> int:
    """Significant decimal places; trailing zeros do not count."""
    _, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or not any(digits):
        return 0
    trailing = 0
    for digit in reversed(digits):
        if digit != 0:
            break
        trailing += 1
    effective = exponent + trailing
    return -effective if effective < 0 else 0


def _exact_decimal(
    value: str | Decimal | int, *, field: str, pattern: re.Pattern[str], example: str
) -> Decimal:
    if isinstance(value, (bool, float)):
        raise ValidationError(f"{field} must be an exact decimal like {example}, got {value!r}")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str) and pattern.match(value.strip()):
        return Decimal(value.strip())
    raise ValidationError(f"{field} must be an exact decimal like {example}, got {value!r}")


def parse_rate(value: str | Decimal | int) -> Decimal:
    """Judge an exact reference rate; floats are refused, never rounded."""
    rate = _exact_decimal(value, field="rate", pattern=_RATE_RE, example="1.0850")
    if not rate.is_finite() or rate <= 0:
        raise ValidationError(f"rate must be greater than zero, got {value!r}")
    if rate > MAX_RATE:
        raise ValidationError(f"rate {value!r} is implausibly large")
    if _decimal_places(rate) > MAX_RATE_PLACES:
        raise ValidationError(
            f"rate supports at most {MAX_RATE_PLACES} decimal places, got {value!r}"
        )
    return rate


def parse_amount(value: str | Decimal | int) -> Decimal:
    """Judge an exact conversion amount (negative amounts are credits)."""
    amount = _exact_decimal(value, field="amount", pattern=_AMOUNT_RE, example="1250.00")
    if not amount.is_finite() or abs(amount) > MAX_AMOUNT:
        raise ValidationError(f"amount {value!r} is implausibly large")
    if _decimal_places(amount) > MAX_AMOUNT_PLACES:
        raise ValidationError(
            f"amount supports at most {MAX_AMOUNT_PLACES} decimal places, got {value!r}"
        )
    return amount


def entity_id(base: str, quote: str, day: date) -> str:
    return f"{base}/{quote}/{day.isoformat()}"


def present_rate(row: sqlite3.Row) -> dict[str, Any]:
    """One stored rate, judged fail-closed before it is shown or used."""
    problem = ""
    try:
        base, quote = clean_pair(str(row["base_currency"]), str(row["quote_currency"]))
        day = require_date(str(row["rate_date"]), field="rate date")
        rate = parse_rate(str(row["rate_text"]))
        source = clean_source(str(row["source"]))
        note = clean_note(str(row["note"]))
        created_by = clean_actor(str(row["created_by"]))
        updated_by = clean_actor(str(row["updated_by"]))
        stamps = {
            stamp: format_ts(parse_ts(str(row[stamp]), field=stamp))
            for stamp in ("created_at", "updated_at")
        }
        checks = [
            (
                (base, quote) == (str(row["base_currency"]), str(row["quote_currency"])),
                "currency codes are not canonical",
            ),
            (
                day.isoformat() == str(row["rate_date"]),
                f"rate date {row['rate_date']!r} is not canonical",
            ),
            (
                canonical_decimal(rate) == str(row["rate_text"]),
                f"rate {row['rate_text']!r} is not canonical",
            ),
            (
                source == str(row["source"]) and note == str(row["note"]),
                "source or note is not canonical",
            ),
            (
                created_by == str(row["created_by"]) and updated_by == str(row["updated_by"]),
                "created_by or updated_by is not canonical",
            ),
            (
                stamps["created_at"] == str(row["created_at"]),
                f"created_at {row['created_at']!r} is not canonical",
            ),
            (
                stamps["updated_at"] == str(row["updated_at"]),
                f"updated_at {row['updated_at']!r} is not canonical",
            ),
            (str(row["updated_at"]) >= str(row["created_at"]), "updated_at is before created_at"),
        ]
        problem = next((message for ok, message in checks if not ok), "")
    except ValidationError as exc:
        problem = str(exc)
    if problem:
        raise DatabaseError(f"fx reference rate row {row['id']} is incoherent: {problem}")
    return {
        "id": int(row["id"]),
        "pair": f"{base}/{quote}",
        "base_currency": base,
        "quote_currency": quote,
        "date": day.isoformat(),
        "rate": canonical_decimal(rate),
        "source": source,
        "note": note,
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }
