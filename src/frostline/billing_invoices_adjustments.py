"""Draft invoice adjustments: manual lines and total recomputation.

Split out of :mod:`frostline.billing_invoices` (which owns draft
generation and reads); ``add_adjustment`` is re-exported there so
callers see one invoice module. Only draft invoices can be adjusted:
once issued, a correction belongs on its own document.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db, tax
from frostline.errors import StateError, ValidationError
from frostline.money import format_money, tax_cents
from frostline.validation import require_text

_audit = audit.entity_recorder("invoice", "invoice")


def _recompute_totals(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Refresh subtotal/tax/total from lines; call inside a transaction."""
    total_row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS subtotal FROM invoice_lines WHERE invoice_id = ?",
        (int(row["id"]),),
    ).fetchone()
    subtotal = int(total_row["subtotal"])
    # An invoice priced under a tax profile reprices per kind at its
    # snapshotted rates; otherwise the stored rate-card rate applies.
    # An invoice created outside generate_invoice has neither; keep
    # its tax as-is rather than inventing one.
    profile_tax = tax.recompute_invoice_tax(conn, int(row["id"]))
    if profile_tax is not None:
        tax_amount = profile_tax
    else:
        bps = _stored_tax_bps(conn, str(row["number"]))
        tax_amount = int(row["tax_cents"]) if bps is None else tax_cents(subtotal, bps)
    conn.execute(
        "UPDATE invoices SET subtotal_cents = ?, tax_cents = ?, total_cents = ? WHERE id = ?",
        (subtotal, tax_amount, subtotal + tax_amount, int(row["id"])),
    )


def add_adjustment(
    conn: sqlite3.Connection,
    number: str,
    *,
    amount_cents: int,
    description: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a manual adjustment line to a draft invoice.

    Positive amounts charge more (a forklift fee, a damage claim);
    negative amounts credit the customer. The subtotal may reach zero
    but never below it: a net credit belongs on its own document.
    """
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents == 0:
        raise ValidationError(
            f"adjustment amount must be a non-zero number of cents, got {amount_cents!r}"
        )
    text = require_text(description, field="adjustment description")
    with db.transaction(conn):
        row = _invoice_row(conn, number)
        if row["status"] != "draft":
            raise StateError(
                f"invoice {row['number']} is {row['status']}; only draft invoices can be adjusted"
            )
        if int(row["subtotal_cents"]) + amount_cents < 0:
            raise ValidationError(
                f"adjustment of {format_money(amount_cents)} would take invoice "
                f"{row['number']} below zero (subtotal {format_money(int(row['subtotal_cents']))})"
            )
        conn.execute(
            "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
            "unit_cents, amount_cents) VALUES (?, 'adjustment', ?, 0, 0, ?)",
            (int(row["id"]), text, amount_cents),
        )
        _recompute_totals(conn, row)
        _audit(
            conn,
            actor,
            "adjust",
            str(row["number"]),
            {"amount_cents": amount_cents, "description": text},
        )
    return get_invoice(conn, str(row["number"]))


# Helpers from billing_invoices, imported last: that module
# re-exports add_adjustment from here, so importing them at the top
# would make this module fail to load when imported first. The
# functions above only call them at runtime.
from frostline.billing_invoices import (  # noqa: E402
    _invoice_row,
    _stored_tax_bps,
    get_invoice,
)
