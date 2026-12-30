"""Invoice currency snapshots and reads.

Split from ``currency_billing`` (invoice currency previews and
snapshots); the public names are re-exported there so callers see
one module. The shared FX pricing helpers live here because both
the preview in ``currency_billing`` and the issue-time snapshot
price through them.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.currency import _currency_row, _reduced
from frostline.currency_fx import convert_minor, resolve_fx
from frostline.currency_schema import currency_present
from frostline.errors import StateError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts
from frostline.validation import require_positive_int


def _base_amounts(
    subtotal_cents: int,
    tax_cents: int,
    *,
    numerator: int,
    denominator: int,
    from_minor_units: int,
    to_minor_units: int,
) -> tuple[int, int]:
    """Subtotal and tax converted to base minor units at one FX rate.

    The two convert separately and the base total is their sum, so
    the three base figures always reconcile.
    """

    def convert(amount: int) -> int:
        return convert_minor(
            amount,
            rate_numerator=numerator,
            rate_denominator=denominator,
            from_minor_units=from_minor_units,
            to_minor_units=to_minor_units,
        )

    return convert(subtotal_cents), convert(tax_cents)


def _priced_base_amounts(
    conn: sqlite3.Connection,
    currency: Any,
    base: Any,
    *,
    on_date: date,
    missing_rate_message: str,
    subtotal_cents: int,
    tax_cents: int,
) -> tuple[int, int, int, int]:
    """Reduced FX rate and base amounts, refusing a missing rate.

    ``currency`` and ``base`` are rows (or the base-currency dict)
    carrying ``code`` and ``minor_units``. Each caller supplies its
    own missing-rate wording, since a preview and an issue-time
    snapshot tell the operator to do different things next.
    Returns numerator, denominator, subtotal base, tax base.
    """
    rate = resolve_fx(
        conn,
        from_code=str(currency["code"]),
        to_code=str(base["code"]),
        on_date=on_date,
    )
    if rate is None:
        raise StateError(missing_rate_message)
    numerator, denominator = _reduced(*rate)
    subtotal_base, tax_base = _base_amounts(
        subtotal_cents,
        tax_cents,
        numerator=numerator,
        denominator=denominator,
        from_minor_units=int(currency["minor_units"]),
        to_minor_units=int(base["minor_units"]),
    )
    return numerator, denominator, subtotal_base, tax_base


def snapshot_invoice_currency(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    issued_day: date,
    subtotal_cents: int,
    tax_cents: int,
) -> None:
    """Freeze the base-currency equivalent at issue; call in transaction.

    The FX rate covering the issue date prices the snapshot. A
    missing rate refuses the issue (rolling it back) rather than
    issuing an invoice whose base equivalent cannot be stated.
    Invoices without a currency row (legacy, or generated before
    the migration) issue exactly as before.
    """
    if not currency_present(conn):
        return
    checked_id = require_positive_int(invoice_id, field="invoice id")
    row = conn.execute(
        "SELECT * FROM invoice_currencies WHERE invoice_id = ?", (checked_id,)
    ).fetchone()
    if row is None or row["snapshotted_at"]:
        return
    currency_row = _currency_row(conn, str(row["currency_code"]))
    base_row = _currency_row(conn, str(row["base_currency_code"]))
    numerator, denominator, subtotal_base, tax_base = _priced_base_amounts(
        conn,
        currency_row,
        base_row,
        on_date=issued_day,
        missing_rate_message=(
            f"no active FX rate {row['currency_code']}->{row['base_currency_code']} "
            f"covers the issue date {format_date(issued_day)}; record one before issuing"
        ),
        subtotal_cents=subtotal_cents,
        tax_cents=tax_cents,
    )
    conn.execute(
        "UPDATE invoice_currencies SET fx_rate_numerator = ?, "
        "fx_rate_denominator = ?, subtotal_base_cents = ?, tax_base_cents = ?, "
        "total_base_cents = ?, snapshotted_at = ? WHERE invoice_id = ?",
        (
            numerator,
            denominator,
            subtotal_base,
            tax_base,
            subtotal_base + tax_base,
            now_ts(),
            checked_id,
        ),
    )


def invoice_currency(conn: sqlite3.Connection, invoice_id: int) -> dict[str, Any] | None:
    """An invoice's currency record, or None for legacy invoices."""
    if not currency_present(conn):
        return None
    checked_id = require_positive_int(invoice_id, field="invoice id")
    row = conn.execute(
        "SELECT * FROM invoice_currencies WHERE invoice_id = ?", (checked_id,)
    ).fetchone()
    return row_to_dict(row) if row is not None else None
