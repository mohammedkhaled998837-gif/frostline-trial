"""Shared draft-invoice persistence for plain and prorated generation.

Both generators price a preview, then need the same guards (nothing
billable, no overlap with a live invoice) and the same write path
(number allocation, invoice + lines, settings, audit, one
transaction). That shared half lives here exactly once;
``billing_invoices.generate_invoice`` and
``billing_extras_runs.generate_invoice_prorated`` differ only in how
they price and which settings/audit detail they record.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import (
    audit,
    currency,
    db,
    detention_billing,
    shortfall_billing,
    tempering_billing,
)
from frostline import tax_billing as tax
from frostline.errors import ConflictError, ValidationError
from frostline.numbering import next_sequence_number
from frostline.timeutil import now_ts, parse_date


def next_number(conn: sqlite3.Connection, year: int) -> str:
    """Next ``INV-YYYY-NNNN`` number; call inside a transaction."""
    return next_sequence_number(
        conn, prefix="INV", table="invoices", year=year, setting_key=f"invoice_seq:{year}"
    )


def require_billable_no_overlap(
    conn: sqlite3.Connection,
    customer: dict[str, Any],
    preview: dict[str, Any],
    *,
    force: bool,
) -> None:
    """Shared generation guards for plain and prorated invoices.

    Refuses an empty period with nothing billable (almost always a
    wrong date or wrong customer) and refuses to overlap a non-void
    invoice for the same customer; ``force`` overrides both, for
    deliberate re-billing after a voided or corrected run.
    """
    if not preview["lines"] and not force:
        raise ValidationError(
            f"nothing billable for customer {customer['code']} between "
            f"{preview['period_start']} and {preview['period_end']}; "
            "check the customer and period dates before creating a zero invoice"
        )
    if not force:
        overlap = conn.execute(
            "SELECT number, period_start, period_end FROM invoices "
            "WHERE customer_id = ? AND status != 'void' "
            "AND period_start != '' AND period_start <= ? AND period_end >= ? "
            "ORDER BY id LIMIT 1",
            (int(customer["id"]), preview["period_end"], preview["period_start"]),
        ).fetchone()
        if overlap is not None:
            raise ConflictError(
                f"invoice {overlap['number']} already covers "
                f"{overlap['period_start']} to {overlap['period_end']} for customer "
                f"{customer['code']}; open that invoice and void it first, "
                "then bill this period again"
            )


def persist_draft_invoice(
    conn: sqlite3.Connection,
    *,
    customer: dict[str, Any],
    preview: dict[str, Any],
    settings: list[tuple[str, str]],
    audit_action: str,
    audit_detail: dict[str, Any],
    actor: str | None,
) -> str:
    """Persist a priced preview as a draft invoice; return its number.

    One numbering series however the invoice was priced. ``settings``
    are ``(key, value)`` pairs stored verbatim (callers embed the
    invoice number via ``{number}`` placeholders, resolved here once
    the number exists). Number, invoice, lines, settings, and audit
    commit or roll back together.
    """
    year = parse_date(preview["period_end"], field="period end").year
    with db.transaction(conn):
        number = next_number(conn, year)
        cursor = conn.execute(
            "INSERT INTO invoices (customer_id, number, status, period_start, period_end, "
            "subtotal_cents, tax_cents, total_cents, paid_cents, created_at) "
            "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, 0, ?)",
            (
                int(customer["id"]),
                number,
                preview["period_start"],
                preview["period_end"],
                preview["subtotal_cents"],
                preview["tax_cents"],
                preview["total_cents"],
                now_ts(),
            ),
        )
        invoice_id = int(cursor.lastrowid or 0)
        for line in preview["lines"]:
            conn.execute(
                "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
                "unit_cents, amount_cents) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    invoice_id,
                    line["kind"],
                    line["description"],
                    line["qty_units"],
                    line["unit_cents"],
                    line["amount_cents"],
                ),
            )
        # Claim any tempering jobs the preview priced, in this same
        # transaction: if a job was billed by a concurrent invoice
        # first, the claim refuses and the whole draft rolls back
        # rather than charging the job twice.
        tempering_billing.claim_tempering_jobs(
            conn,
            invoice_id=invoice_id,
            invoice_number=number,
            jobs=list(preview.get("tempering_jobs") or []),
            customer_id=int(customer["id"]),
            actor=actor,
        )
        # Same claim discipline for dock detention the preview
        # priced: payer, minutes, and charge are re-derived under
        # the write lock, and a surprise rolls the draft back.
        detention_billing.claim_detention_appointments(
            conn,
            invoice_id=invoice_id,
            invoice_number=number,
            appointments=list(preview.get("detention_appointments") or []),
            customer_id=int(customer["id"]),
            actor=actor,
        )
        # Same claim discipline for contract shortfall the preview
        # priced: each fee is re-derived under the write lock, and
        # a surprise rolls the draft back.
        shortfall_billing.claim_shortfall_charges(
            conn,
            invoice_id=invoice_id,
            invoice_number=number,
            charges=list(preview.get("shortfall_contract_months") or []),
            customer_id=int(customer["id"]),
            actor=actor,
        )
        # Snapshot the per-kind tax breakdown the preview priced, in
        # the same transaction, so adjustments and the tax report
        # read the rates that actually priced this invoice.
        tax.persist_breakdown(conn, invoice_id, list(preview.get("tax_breakdown") or []))
        # Record the invoice currency with the draft; the
        # base-currency equivalent snapshots at issue time, so draft
        # adjustments never leave a stale equivalent behind.
        currency.persist_invoice_currency(conn, invoice_id=invoice_id, preview=preview)
        # The floor and tax rate that priced the draft are stored
        # with it, so a later correction re-derives the minimum
        # top-up and tax at the original terms, never today's card.
        common = [
            ("invoice:{number}:min_charge_cents", preview.get("min_charge_cents")),
            ("invoice:{number}:tax_rate_bps", preview.get("tax_rate_bps")),
        ]
        stored = settings + [(key, str(value)) for key, value in common if value is not None]
        for key, value in stored:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key.format(number=number), value),
            )
        audit.record(conn, actor, audit_action, "invoice", number, audit_detail)
    return number
