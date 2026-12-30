"""FX reference-rate history: published daily rates, nearest prior.

A reference rate is the figure a source published for one ordered
currency pair on one date -- one base-currency unit bought ``rate``
quote-currency units (``EUR/USD 1.0850`` means one euro bought
1.0850 dollars). Rates are exact decimals end to end: stored as
canonical decimal text, parsed back with :class:`~decimal.Decimal`,
and never passed through a float, so the history says exactly what
the source published.

One rate per pair per date keeps lookup deterministic. The source
is provenance for that day's figure, not part of the identity; a
correction replaces rate and source together and is audited with
both the old and new values.

Lookup is nearest-prior: the rate in force on a date is the most
recent one published on or before it, so a weekend or holiday date
resolves to the last publication day. A future rate is never used
for a past date. This history is evidence and reporting input; the
operational rates billing converts at live in the currency
register, and recording a reference rate reprices nothing.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all
from frostline.errors import ValidationError
from frostline.fxhistory_common import (
    clean_code,
    clean_pair,
    clean_source,
    parse_rate,
    present_rate,
)
from frostline.fxhistory_schema import require_fxhistory_schema
from frostline.validation import require_date, require_pagination

__all__ = [  # noqa: RUF022 - grouped by recording, then lookup
    "record_rate",
    "get_rate",
    "list_rates",
    "list_pairs",
    "correct_rate",
    "delete_rate",
    "lookup_rate",
    "convert_amount",
    "parse_rate",
]


def get_rate(
    conn: sqlite3.Connection, base_currency: str, quote_currency: str, rate_date: str
) -> dict[str, Any]:
    """The rate recorded for exactly this pair and date."""
    require_fxhistory_schema(conn)
    base, quote = clean_pair(base_currency, quote_currency)
    day = require_date(rate_date, field="rate date")
    return present_rate(_rate_row(conn, base, quote, day))


def list_rates(
    conn: sqlite3.Connection,
    *,
    base_currency: str | None = None,
    quote_currency: str | None = None,
    source: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Recorded rates, newest first within each pair."""
    require_fxhistory_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if base_currency is not None:
        clauses.append("base_currency = ?")
        params.append(clean_code(base_currency, field="base currency"))
    if quote_currency is not None:
        clauses.append("quote_currency = ?")
        params.append(clean_code(quote_currency, field="quote currency"))
    if source is not None:
        clauses.append("source = ? COLLATE NOCASE")
        params.append(clean_source(source))
    start = require_date(date_from, field="date from") if date_from is not None else None
    end = require_date(date_to, field="date to") if date_to is not None else None
    if start is not None and end is not None and end < start:
        raise ValidationError(f"date to {end} is before date from {start}")
    if start is not None:
        clauses.append("rate_date >= ?")
        params.append(start.isoformat())
    if end is not None:
        clauses.append("rate_date <= ?")
        params.append(end.isoformat())
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = fetch_all(
        conn,
        f"{_SELECT}{where} ORDER BY base_currency, quote_currency, rate_date DESC, id DESC "
        "LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [present_rate(row) for row in rows]


def list_pairs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every recorded pair with its span and latest rate."""
    require_fxhistory_schema(conn)
    rows = fetch_all(conn, f"{_SELECT} ORDER BY base_currency, quote_currency, rate_date, id")
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        shown = present_rate(row)
        key = (shown["base_currency"], shown["quote_currency"])
        entry = pairs.setdefault(
            key,
            {
                "pair": shown["pair"],
                "base_currency": key[0],
                "quote_currency": key[1],
                "rates": 0,
                "first_date": shown["date"],
                "last_date": shown["date"],
                "latest_rate": shown["rate"],
                "latest_source": shown["source"],
            },
        )
        entry["rates"] += 1
        entry["last_date"] = shown["date"]
        entry["latest_rate"] = shown["rate"]
        entry["latest_source"] = shown["source"]
    return [pairs[key] for key in sorted(pairs)]


# Lookup and conversion live in ``fxhistory_lookup`` and recording
# in ``fxhistory_recording`` (split for size); re-exported here so
# callers see one FX history module.
from frostline.fxhistory_lookup import (  # noqa: E402
    MAX_AGE_DAYS,  # noqa: F401
    convert_amount,
    lookup_rate,
)
from frostline.fxhistory_recording import (  # noqa: E402
    _SELECT,
    _audit,  # noqa: F401
    _identity_rows,  # noqa: F401
    _rate_row,
    correct_rate,
    delete_rate,
    record_rate,
)
