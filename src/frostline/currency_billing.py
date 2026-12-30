"""Invoice currency previews and snapshots.

Split from ``currency`` (currencies, FX rates, conversion); the
public names are re-exported there so callers see one module.
Rate-card currency assignment lives in ``currency_rate_cards`` and
the issue-time snapshot in ``currency_invoice_snapshot``; both are
re-exported here.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.currency import _currency_code, _currency_row, base_currency
from frostline.currency_schema import currency_present
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.timeutil import format_date
from frostline.validation import require_positive_int


def _assigned_currency(conn: sqlite3.Connection, rate_card_ids: list[int]) -> sqlite3.Row | None:
    """The one currency the given cards price in, or None for base.

    Prorated previews span several cards; if they disagree on
    currency the invoice would mix currencies line by line, so that
    refuses instead of converting some segments silently.
    """
    if not isinstance(rate_card_ids, list):
        raise ValidationError(f"rate card ids must be a list, got {rate_card_ids!r}")
    codes: dict[str, sqlite3.Row] = {}
    for raw_card_id in rate_card_ids:
        card_id = require_positive_int(raw_card_id, field="rate card id")
        row = _card_currency_row(conn, card_id)
        if row is not None:
            codes[str(row["code"])] = row
    if len(codes) > 1:
        raise StateError(
            "rate cards price in different currencies ("
            + ", ".join(sorted(codes))
            + "); an invoice cannot mix currencies"
        )
    return next(iter(codes.values()), None)


def _empty_preview_currency() -> dict[str, Any]:
    return {
        "currency_code": None,
        "base_currency_code": None,
        "fx_rate_numerator": None,
        "fx_rate_denominator": None,
        "subtotal_base_cents": None,
        "tax_base_cents": None,
        "total_base_cents": None,
    }


def preview_currency(
    conn: sqlite3.Connection,
    *,
    rate_card_ids: list[int],
    on_date: date,
    subtotal_cents: int,
    tax_cents: int,
) -> dict[str, Any]:
    """Currency fields for a charge preview, priced as of ``on_date``.

    All ``None`` when the currency tables are absent, or when no
    base currency is designated and the cards are unassigned: the
    legacy base-currency path, unchanged. Subtotal and tax convert
    separately and the base total is their sum, so the three base
    figures always reconcile.
    """
    if not currency_present(conn):
        return _empty_preview_currency()
    assigned = _assigned_currency(conn, rate_card_ids)
    base = base_currency(conn)
    if assigned is None and base is None:
        return _empty_preview_currency()
    if base is None:
        if assigned is None:  # unassigned handled above
            raise DatabaseError("assigned currency vanished during preview pricing")
        raise StateError(
            f"rate card prices in {assigned['code']} but no base currency is "
            "designated; set one with currency set-base"
        )
    currency_row = assigned
    if currency_row is None:
        currency_row = _currency_row(conn, str(base["code"]))
    elif currency_row["status"] != "active":
        raise StateError(
            f"currency {currency_row['code']} is retired; "
            "reassign the rate card before billing in it"
        )
    numerator, denominator, subtotal_base, tax_base = _priced_base_amounts(
        conn,
        currency_row,
        base,
        on_date=on_date,
        missing_rate_message=(
            f"no active FX rate {currency_row['code']}->{base['code']} covers "
            f"{format_date(on_date)}; record one before billing in "
            f"{currency_row['code']}"
        ),
        subtotal_cents=subtotal_cents,
        tax_cents=tax_cents,
    )
    return {
        "currency_code": str(currency_row["code"]),
        "base_currency_code": str(base["code"]),
        "fx_rate_numerator": numerator,
        "fx_rate_denominator": denominator,
        "subtotal_base_cents": subtotal_base,
        "tax_base_cents": tax_base,
        "total_base_cents": subtotal_base + tax_base,
    }


def persist_invoice_currency(
    conn: sqlite3.Connection, *, invoice_id: int, preview: dict[str, Any]
) -> None:
    """Record a draft invoice's currency; snapshot happens at issue.

    No-op for legacy previews (no currency fields) and databases
    without the currency tables. Call inside the persist transaction.
    """
    if not currency_present(conn) or not preview.get("currency_code"):
        return
    checked_id = require_positive_int(invoice_id, field="invoice id")
    currency_code = _currency_code(str(preview["currency_code"]))
    base_code = _currency_code(
        str(preview.get("base_currency_code") or ""), field="base currency code"
    )
    existing = conn.execute(
        "SELECT currency_code, base_currency_code FROM invoice_currencies WHERE invoice_id = ?",
        (checked_id,),
    ).fetchone()
    if existing is not None:
        if (
            str(existing["currency_code"]) != currency_code
            or str(existing["base_currency_code"]) != base_code
        ):
            raise StateError(
                f"invoice already records currency {existing['currency_code']} "
                f"(base {existing['base_currency_code']}); refusing to reprice "
                f"it in {currency_code}"
            )
        return
    conn.execute(
        "INSERT INTO invoice_currencies (invoice_id, currency_code, "
        "base_currency_code) VALUES (?, ?, ?)",
        (checked_id, currency_code, base_code),
    )


# Rate-card assignment is implemented in currency_rate_cards and
# the invoice snapshot in currency_invoice_snapshot; the re-exports
# keep ``currency_billing.assign_rate_card_currency``,
# ``currency_billing.snapshot_invoice_currency``, and friends
# working for existing callers. ``preview_currency`` above prices
# through the re-exported ``_priced_base_amounts`` at call time.
from frostline.currency_invoice_snapshot import _base_amounts as _base_amounts  # noqa: E402, PLC0414
from frostline.currency_invoice_snapshot import (  # noqa: E402
    _priced_base_amounts as _priced_base_amounts,  # noqa: PLC0414
)
from frostline.currency_invoice_snapshot import invoice_currency as invoice_currency  # noqa: E402, PLC0414
from frostline.currency_invoice_snapshot import (  # noqa: E402
    snapshot_invoice_currency as snapshot_invoice_currency,  # noqa: PLC0414
)
from frostline.currency_rate_cards import _card_currency_row as _card_currency_row  # noqa: E402, PLC0414
from frostline.currency_rate_cards import (  # noqa: E402
    assign_rate_card_currency as assign_rate_card_currency,  # noqa: PLC0414
)
from frostline.currency_rate_cards import (  # noqa: E402
    clear_rate_card_currency as clear_rate_card_currency,  # noqa: PLC0414
)
from frostline.currency_rate_cards import rate_card_currency as rate_card_currency  # noqa: E402, PLC0414
