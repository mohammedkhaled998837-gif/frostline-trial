"""Credit-note issue helpers: the FX snapshot frozen at issue.

Split from ``billing_extras`` at the issue seam; that module owns
issuing and reading credit notes and imports the snapshot helper
from here.
"""

from __future__ import annotations

import sqlite3
from math import gcd
from typing import Any

from frostline import currency
from frostline.billing_completeness_schema import billing_completeness_present
from frostline.currency_schema import currency_present
from frostline.errors import StateError
from frostline.timeutil import now_ts, parse_date


def snapshot_credit_currency(
    conn: sqlite3.Connection,
    *,
    credit_note_id: int,
    invoice_id: int,
    amount_cents: int,
    issued_day: str,
) -> dict[str, Any] | None:
    """Freeze the reversed currency and FX rate; call in transaction.

    The source invoice's own snapshot prices the credit: a credit
    reverses an original charge, so it converts at the rate the
    invoice converted at, even when that rate's window has closed.
    An invoice currency row that was never snapshotted (issued
    before snapshots existed) prices at the FX rate covering the
    credit's issue date instead, and a missing rate refuses the
    issue rather than recording a credit whose base equivalent
    cannot be stated. No snapshot table or no invoice currency
    record means the legacy path, unchanged.
    """
    if not billing_completeness_present(conn) or not currency_present(conn):
        return None
    invoice_currency = currency.invoice_currency(conn, invoice_id)
    if invoice_currency is None:
        return None
    currency_code = str(invoice_currency["currency_code"])
    base_code = str(invoice_currency["base_currency_code"])
    if invoice_currency["snapshotted_at"]:
        raw_numerator = invoice_currency["fx_rate_numerator"]
        raw_denominator = invoice_currency["fx_rate_denominator"]
        if (
            not isinstance(raw_numerator, int)
            or isinstance(raw_numerator, bool)
            or not isinstance(raw_denominator, int)
            or isinstance(raw_denominator, bool)
            or raw_numerator <= 0
            or raw_denominator <= 0
            or not currency_code
            or not base_code
        ):
            raise StateError(
                "the source invoice FX snapshot is incomplete; repair its "
                "currency record before issuing a credit against it"
            )
        numerator = raw_numerator
        denominator = raw_denominator
    else:
        rate = currency.resolve_fx(
            conn,
            from_code=currency_code,
            to_code=base_code,
            on_date=parse_date(issued_day, field="issued at"),
        )
        if rate is None:
            raise StateError(
                f"no active FX rate {currency_code}->{base_code} covers the "
                f"credit note issue date {issued_day}; record one before "
                "issuing a credit against this invoice"
            )
        divisor = gcd(*rate)
        numerator, denominator = rate[0] // divisor, rate[1] // divisor
    amount_base = currency.convert_minor(
        amount_cents,
        rate_numerator=numerator,
        rate_denominator=denominator,
        from_minor_units=int(currency.get_currency(conn, currency_code)["minor_units"]),
        to_minor_units=int(currency.get_currency(conn, base_code)["minor_units"]),
    )
    conn.execute(
        "INSERT INTO credit_note_currencies (credit_note_id, currency_code, "
        "base_currency_code, fx_rate_numerator, fx_rate_denominator, "
        "amount_base_cents, snapshotted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            credit_note_id,
            currency_code,
            base_code,
            numerator,
            denominator,
            amount_base,
            now_ts(),
        ),
    )
    return {
        "currency_code": currency_code,
        "base_currency_code": base_code,
        "fx_rate_numerator": numerator,
        "fx_rate_denominator": denominator,
        "amount_base_cents": amount_base,
    }
