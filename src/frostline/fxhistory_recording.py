"""FX reference-rate recording: record, correct, and delete rates.

Split from ``fxhistory`` for size; the lookup and conversion side
stays there, and ``fxhistory`` re-exports these names so callers
see one FX history module.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from typing import Any

from frostline import audit
from frostline.db import fetch_all, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError
from frostline.fxhistory_common import (
    canonical_decimal,
    clean_actor,
    clean_note,
    clean_pair,
    clean_source,
    entity_id,
    parse_rate,
    present_rate,
)
from frostline.fxhistory_schema import require_fxhistory_schema
from frostline.timeutil import creation_stamps, now_ts
from frostline.validation import require_date

_SELECT = "SELECT * FROM fx_reference_rates"
_audit = audit.entity_recorder("fx_reference_rate", "fx_reference_rate")


def _clean_identity(
    base_currency: str, quote_currency: str, rate_date: str
) -> tuple[str, str, date]:
    base, quote = clean_pair(base_currency, quote_currency)
    return base, quote, require_date(rate_date, field="rate date")


def _identity_rows(conn: sqlite3.Connection, base: str, quote: str, day: date) -> list[sqlite3.Row]:
    # The unique index is case-sensitive, so a hand-restored twin
    # with lower-case codes can sit beside the canonical row; judge
    # every spelling of the identity instead of picking one silently.
    rows = fetch_all(
        conn,
        f"{_SELECT} WHERE base_currency = ? COLLATE NOCASE "
        "AND quote_currency = ? COLLATE NOCASE AND rate_date = ?",
        (base, quote, day.isoformat()),
    )
    for row in rows:
        present_rate(row)
    if len(rows) > 1:
        raise DatabaseError(
            f"fx reference rate {entity_id(base, quote, day)} is incoherent: "
            "duplicate rows share one identity"
        )
    return rows


def _rate_row(conn: sqlite3.Connection, base: str, quote: str, day: date) -> sqlite3.Row:
    rows = _identity_rows(conn, base, quote, day)
    if not rows:
        raise NotFoundError("fx reference rate", entity_id(base, quote, day))
    return rows[0]


def record_rate(
    conn: sqlite3.Connection,
    base_currency: str,
    quote_currency: str,
    rate_date: str,
    rate: str | Decimal | int,
    *,
    source: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record one published reference rate for a pair on a date."""
    require_fxhistory_schema(conn)
    base, quote, day = _clean_identity(base_currency, quote_currency, rate_date)
    cleaned_rate = canonical_decimal(parse_rate(rate))
    cleaned_source = clean_source(source)
    cleaned_note = clean_note(note)
    cleaned_actor = clean_actor(actor)
    created = now_ts()
    with transaction(conn):
        if _identity_rows(conn, base, quote, day):
            raise ConflictError(
                f"{base}/{quote} already has a reference rate on {day.isoformat()}; "
                "correct it instead of recording a second one"
            )
        conn.execute(
            "INSERT INTO fx_reference_rates (base_currency, quote_currency, rate_date, "
            "rate_text, source, note, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                base,
                quote,
                day.isoformat(),
                cleaned_rate,
                cleaned_source,
                cleaned_note,
                *creation_stamps(created, cleaned_actor),
            ),
        )
        detail = {"rate": cleaned_rate, "source": cleaned_source}
        _audit(conn, cleaned_actor, "recorded", entity_id(base, quote, day), detail)
        row = _rate_row(conn, base, quote, day)
    return present_rate(row)


def correct_rate(
    conn: sqlite3.Connection,
    base_currency: str,
    quote_currency: str,
    rate_date: str,
    *,
    rate: str | Decimal | int | None = None,
    source: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Correct a recorded rate in place; identity fields never move."""
    require_fxhistory_schema(conn)
    base, quote, day = _clean_identity(base_currency, quote_currency, rate_date)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = present_rate(_rate_row(conn, base, quote, day))
        updates: dict[str, str] = {}
        if rate is not None:
            updates["rate"] = canonical_decimal(parse_rate(rate))
        if source is not None:
            updates["source"] = clean_source(source)
        if note is not None:
            updates["note"] = clean_note(note)
        changed = [field for field, value in updates.items() if value != current[field]]
        if not changed:
            return {**current, "changed": []}
        final = {**current, **{field: updates[field] for field in changed}}
        conn.execute(
            "UPDATE fx_reference_rates SET rate_text = ?, source = ?, note = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (final["rate"], final["source"], final["note"], now_ts(), cleaned_actor, current["id"]),
        )
        detail = {
            "changed": changed,
            "from": {field: current[field] for field in changed},
            "to": {field: final[field] for field in changed},
        }
        _audit(conn, cleaned_actor, "corrected", entity_id(base, quote, day), detail)
        row = _rate_row(conn, base, quote, day)
    return {**present_rate(row), "changed": changed}


def delete_rate(
    conn: sqlite3.Connection,
    base_currency: str,
    quote_currency: str,
    rate_date: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Delete one recorded rate outright (a wrong publication, removed)."""
    require_fxhistory_schema(conn)
    base, quote, day = _clean_identity(base_currency, quote_currency, rate_date)
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        current = present_rate(_rate_row(conn, base, quote, day))
        conn.execute("DELETE FROM fx_reference_rates WHERE id = ?", (current["id"],))
        detail = {"rate": current["rate"], "source": current["source"]}
        _audit(conn, cleaned_actor, "deleted", entity_id(base, quote, day), detail)
    return {
        "deleted": True,
        "pair": current["pair"],
        "date": current["date"],
        "rate": current["rate"],
        "source": current["source"],
    }
