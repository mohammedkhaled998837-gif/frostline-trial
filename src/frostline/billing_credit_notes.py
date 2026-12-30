"""Credit-note issue helpers: numbering, credited totals, line checks.

Split from :mod:`frostline.billing_extras` (which owns issuing and
reading credit notes and re-exports these helpers) so each module
stays reviewable. The helpers re-check creditability under the
write lock so two concurrent issuers can never together credit
more than an invoice, or one of its lines, is worth.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.billing_extras import CREDITABLE_STATUSES, invoice_row
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.money import format_money
from frostline.numbering import next_sequence_number
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import require_positive_int


def _next_number(conn: sqlite3.Connection, year: int) -> str:
    """Next ``CN-YYYY-NNNN`` number; call inside a transaction."""
    return next_sequence_number(
        conn, prefix="CN", table="credit_notes", year=year, setting_key=f"credit_note_seq:{year}"
    )


def _credited_against_invoice(conn: sqlite3.Connection, invoice_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM credit_notes "
        "WHERE invoice_id = ? AND status != 'void'",
        (invoice_id,),
    ).fetchone()
    return int(row["total"])


def _credited_against_line(conn: sqlite3.Connection, invoice_line_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(credit_note_lines.amount_cents), 0) AS total "
        "FROM credit_note_lines JOIN credit_notes "
        "ON credit_notes.id = credit_note_lines.credit_note_id "
        "WHERE credit_note_lines.invoice_line_id = ? AND credit_notes.status != 'void'",
        (invoice_line_id,),
    ).fetchone()
    return int(row["total"])


def _issue_audit_detail(
    *,
    invoice_number: str,
    amount_cents: int,
    reason: str,
    line_based: bool,
    snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    """Audit detail for an issued note, with its FX snapshot if any."""
    detail: dict[str, Any] = {
        "invoice_number": invoice_number,
        "amount_cents": amount_cents,
        "reason": reason,
        "line_based": line_based,
    }
    if snapshot is not None:
        detail["currency_code"] = snapshot["currency_code"]
        detail["base_currency_code"] = snapshot["base_currency_code"]
        detail["amount_base_cents"] = snapshot["amount_base_cents"]
    return detail


def _parse_credit_lines(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    lines: list[tuple[int, int]],
) -> list[tuple[int, int, str, int]]:
    """Validate (line_id, amount) pairs against the invoice's lines."""
    if not isinstance(lines, (list, tuple)):
        raise ValidationError(f"credit lines must be a list of pairs, got {lines!r}")
    specs: list[tuple[int, int, str, int]] = []
    seen: set[int] = set()
    for entry in lines:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ValidationError(
                f"each credit line must be an (invoice_line_id, amount_cents) pair, got {entry!r}"
            )
        line_id = require_positive_int(entry[0], field="invoice line id")
        amount = require_positive_int(entry[1], field="credit line amount")
        if line_id in seen:
            raise ValidationError(f"invoice line {line_id} is credited twice in one note")
        seen.add(line_id)
        line_row = conn.execute("SELECT * FROM invoice_lines WHERE id = ?", (line_id,)).fetchone()
        if line_row is None:
            raise NotFoundError("invoice line", line_id)
        if int(line_row["invoice_id"]) != int(invoice["id"]):
            raise ValidationError(
                f"invoice line {line_id} does not belong to invoice {invoice['number']}"
            )
        already = _credited_against_line(conn, line_id)
        if already + amount > int(line_row["amount_cents"]):
            raise ValidationError(
                f"crediting {format_money(amount)} against line {line_id} "
                f"({line_row['description']}) exceeds its uncredited remainder of "
                f"{format_money(int(line_row['amount_cents']) - already)}"
            )
        specs.append((line_id, amount, str(line_row["description"]), int(line_row["amount_cents"])))
    return specs


def _rejudge_credit(
    conn: sqlite3.Connection,
    invoice_number: str,
    total: int,
    line_specs: list[tuple[int, int, str, int]],
) -> None:
    """Re-check creditability under the write lock.

    The pre-transaction checks read state a concurrent issuer may
    have changed; two credits must never together exceed the
    invoice total or a line's amount.
    """
    fresh = invoice_row(conn, invoice_number)
    if fresh["status"] not in CREDITABLE_STATUSES:
        raise StateError(
            f"invoice {fresh['number']} is {fresh['status']}; credit notes can only "
            "be issued against issued, overdue, or paid invoices"
        )
    if _credited_against_invoice(conn, int(fresh["id"])) + total > int(fresh["total_cents"]):
        raise ValidationError(
            f"crediting {format_money(total)} against invoice {fresh['number']} "
            "exceeds its uncredited remainder"
        )
    for line_id, amount, _description, line_cap in line_specs:
        if _credited_against_line(conn, line_id) + amount > line_cap:
            raise ValidationError(
                f"crediting {format_money(amount)} against line {line_id} "
                "exceeds its uncredited remainder"
            )


def _clean_issued_ts(issued_at: str | None, invoice: sqlite3.Row) -> str:
    if issued_at is None:
        issued_ts = now_ts()
    elif isinstance(issued_at, str) and issued_at.strip():
        issued_ts = require_not_future(issued_at, field="issued at")
    else:
        raise ValidationError(f"issued at must be an ISO 8601 timestamp, got {issued_at!r}")
    invoice_issued_at = str(invoice["issued_at"] or "")
    if invoice_issued_at and issued_ts < invoice_issued_at:
        raise ValidationError(
            f"credit note issued at {issued_ts} is before invoice "
            f"{invoice['number']} was issued at {invoice_issued_at}"
        )
    return issued_ts
