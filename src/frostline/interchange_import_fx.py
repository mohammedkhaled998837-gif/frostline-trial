"""FX reference-rate handler for snapshot import (version 24).

A rate is named by its ordered currency pair and date, the
history's own unique key, and reconciles normally: a correction
replaces a rate outright and a deletion removes it, so nothing
about a row is terminal. The inverse pair is a separate series
and restores as its own rows. Row shapes are judged canonical,
exactly as the service stores them -- three-letter codes, a
canonical date, and the rate as canonical decimal text (``1.085``,
never ``1.0850`` or a float), so a restored history says exactly
what the source published. The currencies need not exist in the
currency register: the service records reference rates for any
ISO pair, and recording one reprices nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.fxhistory_common import (
    canonical_decimal,
    clean_note,
    clean_pair,
    clean_source,
    entity_id,
    parse_rate,
    refuse_hostile,
)
from frostline.interchange_import_common import _canonical, _required_timestamp, _text
from frostline.validation import optional_text, require_date

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _actor(row: dict[str, Any], field: str) -> str:
    cleaned = _canonical(row, field, optional_text(_text(row, field), field=field, max_length=80))
    refuse_hostile(cleaned, field=field)
    return cleaned


def _rate_row(row: dict[str, Any]) -> tuple[Any, ...]:
    base, quote = clean_pair(_text(row, "base_currency"), _text(row, "quote_currency"))
    _canonical(row, "base_currency", base)
    _canonical(row, "quote_currency", quote)
    day = require_date(_text(row, "rate_date"), field="rate date")
    _canonical(row, "rate_date", day.isoformat())
    rate = canonical_decimal(parse_rate(_text(row, "rate_text")))
    _canonical(row, "rate_text", rate)
    source = _canonical(row, "source", clean_source(_text(row, "source")))
    note = _canonical(row, "note", clean_note(_text(row, "note")))
    created = _required_timestamp(row, "created_at")
    updated = _required_timestamp(row, "updated_at")
    if updated < created:
        raise ValidationError(
            f"fx reference rate {entity_id(base, quote, day)} was updated before it was created"
        )
    return (
        base,
        quote,
        day.isoformat(),
        rate,
        source,
        note,
        created,
        _actor(row, "created_by"),
        updated,
        _actor(row, "updated_by"),
    )


def import_fx_reference_rates(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _rate_row(row)
        base, quote, day = values[0], values[1], values[2]
        existing = imp.conn.execute(
            "SELECT id FROM fx_reference_rates WHERE base_currency = ? "
            "AND quote_currency = ? AND rate_date = ?",
            (base, quote, day),
        ).fetchone()
        existing_id = int(existing["id"]) if existing is not None else None
        imp.upsert(
            "fx_reference_rates",
            f"{base}/{quote}/{day}",
            existing_id,
            insert_sql=(
                "INSERT INTO fx_reference_rates (base_currency, "
                "quote_currency, rate_date, rate_text, source, note, "
                "created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE fx_reference_rates SET base_currency = ?, "
                "quote_currency = ?, rate_date = ?, rate_text = ?, "
                "source = ?, note = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("fx_reference_rates", rows, handle)
