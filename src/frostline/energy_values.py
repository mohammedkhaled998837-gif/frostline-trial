"""Energy dial values and period validation.

Split from :mod:`frostline.energy` (which owns the meter registry
and re-exports these helpers) so each module stays reviewable.
Readings are cumulative dial values in exact integer milli-kWh;
parsing and formatting here never round through a float.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from frostline.errors import ValidationError
from frostline.validation import require_non_negative_int, require_period

MAX_PERIOD_DAYS = 3662


def parse_kwh_milli(text: str, *, field: str = "reading") -> int:
    """Parse a kWh dial value into exact integer milli-kWh.

    ``1234.567`` becomes ``1234567``. Up to three decimal places are
    kept exactly; a fourth is rejected instead of rounded, because a
    meter reading should say what the dial said.
    """
    cleaned = text.strip()
    if cleaned.lower().endswith("kwh"):
        cleaned = cleaned[:-3].strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValidationError(f"{field} must be a kWh value like 1234.567, got {text!r}") from None
    if not value.is_finite():
        raise ValidationError(f"{field} must be a kWh value like 1234.567, got {text!r}")
    if value.as_tuple().exponent < -3:  # type: ignore[operator]
        raise ValidationError(f"{field} supports at most three decimal places, got {text!r}")
    milli = int(value * 1000)
    return require_non_negative_int(milli, field=field)


def format_kwh(milli_kwh: int) -> str:
    """Format milli-kWh as a trimmed kWh string (``1234.567``)."""
    sign = "-" if milli_kwh < 0 else ""
    whole, fraction = divmod(abs(milli_kwh), 1000)
    if fraction == 0:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{fraction:03d}".rstrip("0")


def parse_period(period_start: str, period_end: str) -> tuple[date, date]:
    """Validate an inclusive date period shared by energy reports."""
    return require_period(period_start, period_end, max_days=MAX_PERIOD_DAYS, max_label="energy")
