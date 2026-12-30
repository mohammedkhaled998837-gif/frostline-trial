"""Shared input validation for Frostline services.

Services validate at their boundary so the database only ever holds
values the rest of the system can trust: codes are short and printable,
quantities are positive where physics requires it, temperatures are
exact integer milli-degrees Celsius, and email addresses at least look
like addresses before an invoice is sent to one.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from frostline.errors import ValidationError
from frostline.import_text import looks_double_encoded
from frostline.timeutil import format_date, parse_date

_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]{0,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Plausible cold-storage envelope: blast freezers reach about -40 C and
# chilled rooms stay well under room temperature, but sensors in a hot
# dock can legitimately report far above zero during a failure. The
# bounds reject typos (a missing minus sign is caught by chamber limits,
# a stray digit is caught here) without hiding real excursions.
MIN_TEMP_MILLI = -80_000
MAX_TEMP_MILLI = 80_000


def _require_str(value: object, *, field: str) -> str:
    """Reject non-string input with a typed error, never AttributeError.

    Service boundaries are typed ``str``, but hostile callers (JSON
    payloads, snapshot imports) can hand over anything; every text
    helper funnels through here so the failure is always a
    :class:`ValidationError` naming the field.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    return value


def require_date(value: object, *, field: str = "date") -> date:
    """Parse a ``YYYY-MM-DD`` date, rejecting non-string input typed."""
    return parse_date(_require_str(value, field=field), field=field)


def optional_date(value: str | None, *, field: str) -> str:
    """Validate an optional ``YYYY-MM-DD`` date; empty stays empty."""
    if value is None or not value.strip():
        return ""
    return format_date(parse_date(value, field=field))


def require_period(
    period_start: object,
    period_end: object,
    *,
    max_days: int | None = None,
    max_label: str = "billing",
) -> tuple[date, date]:
    """Parse an inclusive period, refusing reversed or over-long spans.

    The one place period boundaries are validated, so every report
    and preview rejects the same reversed period with the same
    message; ``max_days`` caps the inclusive length where a domain
    bounds its scan (billing, energy), named by ``max_label``.
    """
    start = require_date(period_start, field="period start")
    end = require_date(period_end, field="period end")
    if end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    if max_days is not None and (end - start).days + 1 > max_days:
        raise ValidationError(f"{max_label} period {start} to {end} is longer than {max_days} days")
    return start, end


def refuse_damaged_text(cleaned: str, *, field: str) -> None:
    """Refuse text whose letters were damaged before it arrived.

    The import-file checks guard files; the same damage pasted
    into a screen form or typed at the CLI must not store either:
    the replacement character means letters were already lost,
    double-encoded Arabic would print garbled on invoices, and a
    bidi override (U+202A-U+202E, U+2066-U+2069) can make a name
    display in a different order than it is stored. Name the
    field so the operator fixes that value, not the whole form.
    """
    if "\ufffd" in cleaned:
        raise ValidationError(
            f"{field} contains the replacement character '�', which "
            "means some letters were already lost before this text "
            "reached Frostline. Type the correct text and try again; "
            "nothing was saved."
        )
    for char in cleaned:
        code = ord(char)
        if 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
            raise ValidationError(
                f"{field} must not contain direction-override "
                f"characters (U+{code:04X}), which can make the text "
                "display in a different order than it is stored. "
                "Remove them and try again; nothing was saved."
            )
    if looks_double_encoded(cleaned):
        sample = cleaned if len(cleaned) <= 32 else cleaned[:32] + "…"
        raise ValidationError(
            f"{field} looks like Arabic text damaged by double "
            f"encoding: {sample!r}. Its letters were read through "
            "the wrong encoding, so storing it would put a garbled "
            "name on file. Type the correct text and try again; "
            "nothing was saved."
        )


def require_text(value: str, *, field: str, max_length: int = 200) -> str:
    """Trim and require a non-empty string within a length bound."""
    cleaned = _require_str(value, field=field).strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters")
    refuse_damaged_text(cleaned, field=field)
    return cleaned


def optional_text(value: str | None, *, field: str, max_length: int = 500) -> str:
    """Trim an optional string; ``None`` becomes the empty string."""
    if value is None:
        return ""
    cleaned = _require_str(value, field=field).strip()
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters")
    refuse_damaged_text(cleaned, field=field)
    return cleaned


def require_code(value: str, *, field: str = "code") -> str:
    """Validate a short identifier code and return it upper-cased.

    Codes are the names operators shout across a warehouse and type on
    handhelds, so they are stored in one canonical case: ``fz-01`` and
    ``FZ-01`` are the same chamber.
    """
    # Upper-casing can turn non-ASCII lookalikes into ASCII letters
    # (ß -> SS, ﬀ -> FF); codes must be ASCII as typed, not as folded.
    value = _require_str(value, field=field)
    if not value.strip().isascii():
        raise ValidationError(
            f"{field} must be 1-64 characters of letters, digits, '.', '_', '-' or '/', "
            f"starting with a letter or digit, got {value!r}"
        )
    cleaned = value.strip().upper()
    if not _CODE_RE.match(cleaned):
        raise ValidationError(
            f"{field} must be 1-64 characters of letters, digits, '.', '_', '-' or '/', "
            f"starting with a letter or digit, got {value!r}"
        )
    return cleaned


def require_email(value: str, *, field: str = "email") -> str:
    cleaned = _require_str(value, field=field).strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise ValidationError(f"{field} must be an email address, got {value!r}")
    return cleaned


def optional_email(value: str | None, *, field: str = "email") -> str:
    if value is None or not _require_str(value, field=field).strip():
        return ""
    return require_email(value, field=field)


# SQLite stores signed 64-bit integers; anything larger would surface
# later as an untyped OverflowError at insert time instead of here.
MAX_STORABLE_INT = 2**63 - 1


def require_positive_int(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number, got {value!r}")
    if value <= 0:
        raise ValidationError(f"{field} must be greater than zero, got {value}")
    if value > MAX_STORABLE_INT:
        raise ValidationError(f"{field} is implausibly large, got {value}")
    return value


def require_non_negative_int(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number, got {value!r}")
    if value < 0:
        raise ValidationError(f"{field} cannot be negative, got {value}")
    if value > MAX_STORABLE_INT:
        raise ValidationError(f"{field} is implausibly large, got {value}")
    return value


def require_int_range(value: int, *, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number, got {value!r}")
    if value < minimum or value > maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}, got {value}")
    return value


def parse_temp_milli(text: str, *, field: str = "temperature") -> int:
    """Parse a Celsius temperature into exact integer milli-degrees.

    ``-18.5`` becomes ``-18500``. Up to three decimal places are kept
    exactly; a fourth is rejected instead of rounded, because excursion
    evidence should say what the sensor said.
    """
    cleaned = _require_str(text, field=field).strip().removesuffix("°C").removesuffix("C").strip()
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValidationError(
            f"{field} must be a temperature in Celsius like -18.5, got {text!r}"
        ) from None
    if not value.is_finite():
        raise ValidationError(f"{field} must be a temperature in Celsius like -18.5, got {text!r}")
    if value.as_tuple().exponent < -3:  # type: ignore[operator]
        raise ValidationError(f"{field} supports at most three decimal places, got {text!r}")
    milli = int((value * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    return require_temp_milli(milli, field=field)


def require_temp_milli(milli: int, *, field: str = "temperature") -> int:
    if isinstance(milli, bool) or not isinstance(milli, int):
        raise ValidationError(f"{field} must be a whole number, got {milli!r}")
    if milli < MIN_TEMP_MILLI or milli > MAX_TEMP_MILLI:
        raise ValidationError(
            f"{field} of {format_temp(milli)} is outside the plausible sensor range "
            f"{format_temp(MIN_TEMP_MILLI)} to {format_temp(MAX_TEMP_MILLI)}"
        )
    return milli


def format_temp(milli: int) -> str:
    """Format milli-degrees as ``-18.500C`` trimmed to what matters."""
    sign = "-" if milli < 0 else ""
    absolute = abs(milli)
    whole, fraction = divmod(absolute, 1000)
    if fraction == 0:
        return f"{sign}{whole}.0C"
    trimmed = f"{fraction:03d}".rstrip("0")
    return f"{sign}{whole}.{trimmed}C"


def actor_name(value: str | None) -> str:
    """Normalize the operator name recorded in audit entries."""
    if value is None or not _require_str(value, field="actor").strip():
        return "operator"
    return require_text(value, field="actor", max_length=80)


# Bidi overrides/isolates can spoof what a name appears to say;
# zero-width, soft-hyphen, and direction-mark characters are
# invisible identity padding. Joiners (U+200C/U+200D) stay: real
# names use them.
_INVISIBLE_CHARS = frozenset(
    {0x00AD, 0x034F, 0x061C, 0x180E, 0x200B, 0x200E, 0x200F, 0x2060, 0xFEFF}
)


def refuse_hostile_text(
    text: str, *, field: str, multiline: bool = False, refuse_invisible: bool = False
) -> None:
    """Refuse surrogates, controls, and bidi overrides in free text.

    Lone surrogates would crash raw at the sqlite bind; C0/C1
    controls and DEL have no place in operator wording; bidi
    overrides can spoof what a name or label appears to say.
    ``multiline`` lets notes keep their newlines and tabs, and
    ``refuse_invisible`` additionally refuses zero-width padding
    where the text is an identity (names, owners, actors).
    """
    for char in text:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            raise ValidationError(f"{field} must not contain surrogate characters")
        if multiline and char in "\n\t":
            continue
        if (
            code < 32
            or 127 <= code < 160
            or 0x202A <= code <= 0x202E
            or 0x2066 <= code <= 0x2069
            or (refuse_invisible and code in _INVISIBLE_CHARS)
        ):
            raise ValidationError(f"{field} must not contain control characters")


def refuse_folding_lookalikes(text: str, *, field: str) -> None:
    """Refuse non-ASCII characters that fold or normalize to ASCII.

    The Kelvin sign folds to "k", a ligature to "ff", and a
    fullwidth letter normalizes to its ASCII twin, so such a
    spelling can shadow the ASCII name while looking identical on
    screen; genuine non-ASCII names still pass.
    """
    for char in text:
        if not char.isascii() and (
            char.casefold().isascii() or unicodedata.normalize("NFKC", char).isascii()
        ):
            raise ValidationError(f"{field} must not contain lookalike characters, got {text!r}")


def clean_collapsed_text(value: str, *, field: str, maximum: int, required: bool) -> str:
    """Clean one-line operator wording to its canonical stored form.

    Hostile, invisible, and folding-lookalike characters are refused
    before whitespace runs collapse to single spaces, so the stored
    text reads exactly as it displays; ``required`` wording must
    survive that collapse and nothing may exceed ``maximum``.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text, got {value!r}")
    refuse_hostile_text(value, field=field, refuse_invisible=True)
    refuse_damaged_text(value, field=field)
    refuse_folding_lookalikes(value, field=field)
    cleaned = " ".join(value.split())
    if required and not cleaned:
        raise ValidationError(f"{field} must be 1-{maximum} characters")
    if len(cleaned) > maximum:
        raise ValidationError(f"{field} must be at most {maximum} characters")
    return cleaned


AGING_BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_90_plus")


def aging_bucket(days_overdue: int) -> str:
    """Overdue-aging bucket for a balance, shared by money reports."""
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "days_1_30"
    if days_overdue <= 60:
        return "days_31_60"
    if days_overdue <= 90:
        return "days_61_90"
    return "days_90_plus"


# Query/paging helpers live in ``validation_query``; re-exported here so
# existing ``frostline.validation`` imports keep working. The import sits
# at the bottom because that module builds on the core helpers above.
__all__ = [
    "AGING_BUCKETS",
    "MAX_STORABLE_INT",
    "MAX_TEMP_MILLI",
    "MIN_TEMP_MILLI",
    "CappedKwargs",
    "ListKwargs",
    "PageKwargs",
    "actor_name",
    "add_filter",
    "aging_bucket",
    "capped_limit",
    "capped_select",
    "choice_clause",
    "clean_collapsed_text",
    "code_clause",
    "format_temp",
    "like_term",
    "optional_date",
    "optional_email",
    "optional_text",
    "paged_select",
    "pagination_params",
    "parse_temp_milli",
    "presented_capped",
    "presented_choice_page",
    "presented_page",
    "refuse_folding_lookalikes",
    "refuse_hostile_text",
    "registry_page",
    "require_choice",
    "require_code",
    "require_date",
    "require_email",
    "require_int_range",
    "require_limit",
    "require_non_negative_int",
    "require_pagination",
    "require_period",
    "require_positive_int",
    "require_temp_milli",
    "require_text",
    "search_page",
    "status_filter",
    "status_search_clauses",
    "where_clause",
    "where_suffix",
]

from frostline.validation_query import (  # noqa: E402
    CappedKwargs,
    ListKwargs,
    PageKwargs,
    add_filter,
    capped_limit,
    capped_select,
    choice_clause,
    code_clause,
    like_term,
    paged_select,
    pagination_params,
    presented_capped,
    presented_choice_page,
    presented_page,
    registry_page,
    require_choice,
    require_limit,
    require_pagination,
    search_page,
    status_filter,
    status_search_clauses,
    where_clause,
    where_suffix,
)
