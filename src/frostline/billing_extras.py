"""Credit notes: the document a genuine customer credit belongs on.

Round 1 deliberately rejected overpayment and pointed operators at an
adjustment on a future invoice. That works for small corrections, but
a credit against an invoice that has already been issued (or paid)
needs its own auditable document. A credit note is issued against one
source invoice, then either applied to open invoices of the same
customer, refunded in cash, or voided while still untouched.

Applying credit posts a ``payments`` row with method ``credit`` and
the credit note number as its reference, inside the same transaction
as the ``credit_applications`` record. That is deliberate: invoice
balances, customer balances, and the aging report already understand
payments, so credit reduces what a customer owes everywhere without
any report needing a second, divergent definition of "owed". The
unapplied remainder is tracked on the note itself
(``amount - applied - refunded``) and reported separately, because
money the warehouse owes back is not the same as money owed to it.

This module issues credit notes; reading them back (get, list,
and unapplied sums) lives in ``billing_credit_note_queries`` and
is re-exported here. The issue-time validation helpers live in
``billing_credit_notes``, applying,
refunding, and voiding in ``billing_extras_apply``, statements in
``billing_extras_statements``, dunning in ``billing_extras_dunning``,
and price-change proration plus the recurring billing run in
``billing_extras_runs``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.billing_extras_issue import snapshot_credit_currency
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import now_ts, parse_date
from frostline.validation import require_positive_int, require_text

REFUND_METHODS = ("bank", "card", "cash", "check")
# A credit can only be raised against an invoice the customer has
# actually been billed for; drafts are adjusted, voids are gone.
CREDITABLE_STATUSES = ("issued", "overdue", "paid")

_audit = audit.entity_recorder("credit_note", "credit_note")


def invoice_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """Fetch an invoice by number (any case) or raise NotFoundError."""
    normalized = require_text(number, field="invoice number", max_length=32).upper()
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM invoices WHERE number = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("invoice", normalized)
    return row


def status_for(amount: int, applied: int, refunded: int) -> str:
    """Derive the note status from its counters (void is terminal)."""
    if applied + refunded >= amount:
        return "refunded" if applied == 0 else "applied"
    if applied + refunded > 0:
        return "partially_applied"
    return "open"


def issue_credit_note(
    conn: sqlite3.Connection,
    invoice_number: str,
    *,
    reason: str,
    amount_cents: int | None = None,
    lines: list[tuple[int, int]] | None = None,
    issued_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Issue a credit note against an issued, overdue, or paid invoice.

    Give either a flat ``amount_cents`` or ``lines`` as
    ``(invoice_line_id, amount_cents)`` pairs crediting specific
    invoice lines (the note total is their sum). A line can never be
    credited beyond its own amount across all live credit notes, and
    an invoice can never be credited beyond its total: a credit is a
    reversal of a charge, not a gift card.
    """
    clean_reason = require_text(reason, field="credit reason", max_length=500)
    invoice = invoice_row(conn, invoice_number)
    if invoice["status"] not in CREDITABLE_STATUSES:
        raise StateError(
            f"invoice {invoice['number']} is {invoice['status']}; credit notes can only "
            "be issued against issued, overdue, or paid invoices "
            "(adjust a draft instead)"
        )
    line_specs: list[tuple[int, int, str, int]] = []
    if lines:
        if amount_cents is not None:
            raise ValidationError("give either amount_cents or lines, not both")
        line_specs = _parse_credit_lines(conn, invoice, lines)
        total = sum(amount for _line_id, amount, _desc, _cap in line_specs)
    elif amount_cents is not None:
        total = require_positive_int(amount_cents, field="credit amount")
    else:
        raise ValidationError("give amount_cents or lines to credit")
    already_credited = _credited_against_invoice(conn, int(invoice["id"]))
    if already_credited + total > int(invoice["total_cents"]):
        raise ValidationError(
            f"crediting {format_money(total)} against invoice {invoice['number']} exceeds "
            f"its uncredited remainder of "
            f"{format_money(int(invoice['total_cents']) - already_credited)}"
        )
    issued_ts = _clean_issued_ts(issued_at, invoice)
    year = parse_date(issued_ts[:10], field="issued at").year
    with db.transaction(conn):
        _rejudge_credit(conn, invoice_number, total, line_specs)
        number = _next_number(conn, year)
        cursor = conn.execute(
            "INSERT INTO credit_notes (customer_id, invoice_id, number, status, "
            "amount_cents, reason, issued_at, created_at) "
            "VALUES (?, ?, ?, 'open', ?, ?, ?, ?)",
            (
                int(invoice["customer_id"]),
                int(invoice["id"]),
                number,
                total,
                clean_reason,
                issued_ts,
                now_ts(),
            ),
        )
        note_id = int(cursor.lastrowid or 0)
        for line_id, amount, description, _line_cap in line_specs:
            conn.execute(
                "INSERT INTO credit_note_lines (credit_note_id, invoice_line_id, "
                "description, amount_cents) VALUES (?, ?, ?, ?)",
                (note_id, line_id, description, amount),
            )
        snapshot = snapshot_credit_currency(
            conn,
            credit_note_id=note_id,
            invoice_id=int(invoice["id"]),
            amount_cents=total,
            issued_day=issued_ts[:10],
        )
        _audit(
            conn,
            actor,
            "issue",
            number,
            _issue_audit_detail(
                invoice_number=str(invoice["number"]),
                amount_cents=total,
                reason=clean_reason,
                line_based=bool(line_specs),
                snapshot=snapshot,
            ),
        )
    return get_credit_note(conn, number)


# Credit-note read queries live in billing_credit_note_queries
# (split for size); re-exported here so callers see one
# billing-extras module.
from frostline.billing_credit_note_queries import (  # noqa: E402
    CREDIT_NOTE_STATUSES as CREDIT_NOTE_STATUSES,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    _normalize_number as _normalize_number,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    credit_note_currency as credit_note_currency,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    credit_note_dict as credit_note_dict,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    get_credit_note as get_credit_note,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    list_credit_notes as list_credit_notes,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import note_row as note_row  # noqa: E402, PLC0414
from frostline.billing_credit_note_queries import (  # noqa: E402
    remaining_cents as remaining_cents,  # noqa: PLC0414
)
from frostline.billing_credit_note_queries import (  # noqa: E402
    unapplied_credit_cents as unapplied_credit_cents,  # noqa: PLC0414
)

# Issue-time helpers live in billing_credit_notes (split for size);
# re-exported here so callers see one billing-extras module.
from frostline.billing_credit_notes import _clean_issued_ts as _clean_issued_ts  # noqa: E402, PLC0414
from frostline.billing_credit_notes import (  # noqa: E402
    _credited_against_invoice as _credited_against_invoice,  # noqa: PLC0414
)
from frostline.billing_credit_notes import (  # noqa: E402
    _credited_against_line as _credited_against_line,  # noqa: PLC0414
)
from frostline.billing_credit_notes import (  # noqa: E402
    _issue_audit_detail as _issue_audit_detail,  # noqa: PLC0414
)
from frostline.billing_credit_notes import _next_number as _next_number  # noqa: E402, PLC0414
from frostline.billing_credit_notes import (  # noqa: E402
    _parse_credit_lines as _parse_credit_lines,  # noqa: PLC0414
)
from frostline.billing_credit_notes import _rejudge_credit as _rejudge_credit  # noqa: E402, PLC0414
