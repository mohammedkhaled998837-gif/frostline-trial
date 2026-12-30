"""FX rate resolution and exact minor-unit conversion.

Split from :mod:`frostline.currency_fx`, which keeps the rate
records themselves (create, list, retire).
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

from frostline.currency import (
    MAX_AMOUNT_MINOR,
    MAX_RATE_PART,
    MAX_STORABLE_MINOR,
    _currency_code,
)
from frostline.errors import ValidationError
from frostline.timeutil import format_date
from frostline.validation import require_int_range, require_positive_int


def resolve_fx(
    conn: sqlite3.Connection, *, from_code: str, to_code: str, on_date: date
) -> tuple[int, int] | None:
    """Exact rate converting major units of ``from_code`` to ``to_code``.

    A direct active rate covering the date wins; otherwise the
    inverse pair's rate is reciprocated exactly. ``None`` when
    neither direction is priced on that date.
    """
    from_code = _currency_code(from_code, field="from currency")
    to_code = _currency_code(to_code, field="to currency")
    if isinstance(on_date, datetime) or not isinstance(on_date, date):
        raise ValidationError(f"on date must be a calendar date, got {on_date!r}")
    if from_code == to_code:
        return (1, 1)
    day = format_date(on_date)
    for first, second, invert in ((from_code, to_code, False), (to_code, from_code, True)):
        row = conn.execute(
            "SELECT fx_rates.rate_numerator, fx_rates.rate_denominator FROM fx_rates "
            "JOIN currencies from_cur ON from_cur.id = fx_rates.from_currency_id "
            "JOIN currencies to_cur ON to_cur.id = fx_rates.to_currency_id "
            "WHERE from_cur.code = ? AND to_cur.code = ? AND fx_rates.status = 'active' "
            "AND fx_rates.valid_from <= ? AND (fx_rates.valid_to = '' OR fx_rates.valid_to >= ?) "
            "ORDER BY fx_rates.valid_from DESC, fx_rates.id DESC LIMIT 1",
            (first, second, day, day),
        ).fetchone()
        if row is not None:
            numerator = int(row["rate_numerator"])
            denominator = int(row["rate_denominator"])
            return (denominator, numerator) if invert else (numerator, denominator)
    return None


def convert_minor(
    amount_minor: int,
    *,
    rate_numerator: int,
    rate_denominator: int,
    from_minor_units: int,
    to_minor_units: int,
) -> int:
    """Convert minor units at an exact major-unit rate, half-up once."""
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise ValidationError(f"amount must be integer minor units, got {amount_minor!r}")
    if abs(amount_minor) > MAX_AMOUNT_MINOR:
        raise ValidationError(f"amount {amount_minor} is implausibly large")
    numerator = require_positive_int(rate_numerator, field="rate numerator")
    denominator = require_positive_int(rate_denominator, field="rate denominator")
    if numerator > MAX_RATE_PART or denominator > MAX_RATE_PART:
        raise ValidationError(
            f"FX rate parts cannot exceed {MAX_RATE_PART}, got {numerator}/{denominator}"
        )
    from_units = require_int_range(from_minor_units, field="from minor units", minimum=0, maximum=4)
    to_units = require_int_range(to_minor_units, field="to minor units", minimum=0, maximum=4)
    exponent = to_units - from_units
    if exponent >= 0:
        numerator *= 10**exponent
    else:
        denominator *= 10 ** (-exponent)
    scaled = amount_minor * numerator
    if scaled >= 0:
        result = (2 * scaled + denominator) // (2 * denominator)
    else:
        result = -((2 * (-scaled) + denominator) // (2 * denominator))
    if abs(result) > MAX_STORABLE_MINOR:
        raise ValidationError(f"converted amount {result} is implausibly large")
    return result
