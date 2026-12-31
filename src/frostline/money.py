"""Exact money handling in integer cents.

Warehouse billing never touches floats: every amount in Frostline is an
integer number of cents. Parsing accepts the forms operators actually
type (``12``, ``12.5``, ``12.50``, ``$12.50``, ``1,250.00``) and rejects
anything with more than two decimal places rather than silently
rounding a price someone typed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from frostline.errors import ValidationError

_AMOUNT_RE = re.compile(r"^[+-]?\$?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?$|^[+-]?\$?\d+(?:\.\d{1,2})?$")


def parse_cents(text: str, *, field: str = "amount") -> int:
    """Parse a human money string into integer cents.

    >>> parse_cents("12.50")
    1250
    >>> parse_cents("$1,250")
    125000
    """
    cleaned = text.strip()
    if not cleaned or not _AMOUNT_RE.match(cleaned):
        raise ValidationError(f"{field} must be a money amount like 12 or 12.50, got {text!r}")
    normalized = cleaned.replace("$", "").replace(",", "")
    if len(normalized.lstrip("+-").split(".")[0]) > 15:
        raise ValidationError(f"{field} is implausibly large: {text!r}")
    try:
        value = Decimal(normalized)
    except InvalidOperation:
        raise ValidationError(f"{field} is not a valid money amount: {text!r}") from None
    return int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))


def format_cents(cents: int) -> str:
    """Format integer cents as a plain decimal string, e.g. ``1250 -> '12.50'``."""
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def format_money(cents: int, currency: str = "USD") -> str:
    """Format cents with a currency code, e.g. ``1250 -> 'USD 12.50'``."""
    return f"{currency} {format_cents(cents)}"


def tax_cents(subtotal_cents: int, rate_bps: int) -> int:
    """Tax on a subtotal at a rate in basis points, rounded half-up.

    Basis points keep tax rates exact: 875 bps is 8.75 percent without
    ever representing the rate as a float.
    """
    if rate_bps < 0:
        raise ValidationError(f"tax rate cannot be negative, got {rate_bps} bps")
    numerator = subtotal_cents * rate_bps
    if numerator >= 0:
        return (numerator + 5000) // 10000
    return -((-numerator + 5000) // 10000)


def prorate_cents(total_cents: int, numerator: int, denominator: int) -> int:
    """Return ``total_cents * numerator / denominator`` rounded half-up.

    Used for partial-period storage charges, where a pallet present for
    part of a billing period pays for the days it was actually stored.
    """
    if denominator <= 0:
        raise ValidationError("proration denominator must be positive")
    if numerator < 0:
        raise ValidationError("proration numerator cannot be negative")
    scaled = total_cents * numerator
    if scaled >= 0:
        return (2 * scaled + denominator) // (2 * denominator)
    return -((2 * (-scaled) + denominator) // (2 * denominator))


@dataclass(frozen=True, slots=True)
class Money:
    """An immutable amount in integer cents with safe arithmetic."""

    cents: int

    @classmethod
    def parse(cls, text: str, *, field: str = "amount") -> Money:
        return cls(parse_cents(text, field=field))

    @classmethod
    def zero(cls) -> Money:
        return cls(0)

    def __add__(self, other: Money) -> Money:
        return Money(self.cents + other.cents)

    def __sub__(self, other: Money) -> Money:
        return Money(self.cents - other.cents)

    def __neg__(self) -> Money:
        return Money(-self.cents)

    def times(self, quantity: int) -> Money:
        return Money(self.cents * quantity)

    def is_negative(self) -> bool:
        return self.cents < 0

    def __str__(self) -> str:
        return format_cents(self.cents)
