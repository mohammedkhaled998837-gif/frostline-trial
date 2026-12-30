"""FX reference-rate lookup: nearest prior rate and conversion.

Split from ``fxhistory`` for size; that module re-exports these
names so callers see one FX history module.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from frostline.db import fetch_all
from frostline.errors import NotFoundError, StateError
from frostline.fxhistory_common import (
    canonical_decimal,
    clean_pair,
    entity_id,
    parse_amount,
    present_rate,
)
from frostline.fxhistory_recording import _SELECT
from frostline.fxhistory_schema import require_fxhistory_schema
from frostline.validation import require_date, require_int_range

MAX_AGE_DAYS = 36_600  # a century of staleness is a typo, not a bound


def lookup_rate(
    conn: sqlite3.Connection,
    base_currency: str,
    quote_currency: str,
    on_date: str,
    *,
    max_age_days: int | None = None,
) -> dict[str, Any]:
    """The rate in force on a date: nearest publication on or before it."""
    require_fxhistory_schema(conn)
    base, quote = clean_pair(base_currency, quote_currency)
    day = require_date(on_date, field="lookup date")
    bound = None
    if max_age_days is not None:
        bound = require_int_range(
            max_age_days, field="max age days", minimum=0, maximum=MAX_AGE_DAYS
        )
    # Judge every row of the pair before choosing: a corrupt stored
    # date can sort after the requested date as text and evade a
    # text-ordered nearest-prior query, silently answering from an
    # older rate. Dates are compared as dates, not as strings.
    rows = fetch_all(
        conn,
        f"{_SELECT} WHERE base_currency = ? COLLATE NOCASE AND quote_currency = ? COLLATE NOCASE",
        (base, quote),
    )
    shown_rows = [present_rate(row) for row in rows]
    prior = [shown for shown in shown_rows if shown["date"] <= day.isoformat()]
    if not prior:
        raise NotFoundError("fx reference rate on or before", entity_id(base, quote, day))
    shown = max(prior, key=lambda entry: entry["date"])
    age_days = (day - date.fromisoformat(shown["date"])).days
    if bound is not None and age_days > bound:
        raise StateError(
            f"newest {base}/{quote} reference rate on or before {day.isoformat()} is "
            f"{shown['date']} ({age_days} days old, over the {bound}-day bound)"
        )
    return {
        **shown,
        "requested_date": day.isoformat(),
        "age_days": age_days,
        "exact_match": age_days == 0,
    }


def convert_amount(
    conn: sqlite3.Connection,
    amount: str | Decimal | int,
    base_currency: str,
    quote_currency: str,
    on_date: str,
    *,
    places: int = 2,
    max_age_days: int | None = None,
) -> dict[str, Any]:
    """Convert an amount at the reference rate in force on a date.

    The product is exact; only the presented ``result`` is rounded,
    half-up to ``places``, and ``result_exact`` keeps the unrounded
    figure beside it so the rounding is visible.
    """
    cleaned_amount = parse_amount(amount)
    checked_places = require_int_range(places, field="places", minimum=0, maximum=12)
    found = lookup_rate(conn, base_currency, quote_currency, on_date, max_age_days=max_age_days)
    with localcontext() as context:
        context.prec = 60
        exact = cleaned_amount * Decimal(found["rate"])
        quantum = Decimal(1).scaleb(-checked_places)
        rounded = exact.quantize(quantum, rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = abs(rounded)
    return {
        "amount": canonical_decimal(cleaned_amount),
        "pair": found["pair"],
        "base_currency": found["base_currency"],
        "quote_currency": found["quote_currency"],
        "requested_date": found["requested_date"],
        "rate_date": found["date"],
        "rate": found["rate"],
        "source": found["source"],
        "age_days": found["age_days"],
        "places": checked_places,
        "result": format(rounded, "f"),
        "result_exact": canonical_decimal(exact),
    }
