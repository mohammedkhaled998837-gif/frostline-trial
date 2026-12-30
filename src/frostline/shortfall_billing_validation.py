"""Claim-time validation for shortfall billing.

Split from ``shortfall_billing`` at the 500-line cap: the strict
shape checks a preview reference and the invoice it claims onto
must pass before any link is written.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import ConflictError
from frostline.validation import require_text


def _validate_claim_invoice(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    invoice_number: str,
    customer_id: int | None,
) -> tuple[str, int]:
    """The draft invoice being persisted, and its customer.

    The invoice's own customer is the authority, whether or not the
    caller named the expected customer: a claim onto another
    customer's invoice, a void/issued invoice, or a number that
    does not match the id is a stale preview, not a charge.
    """
    if (
        isinstance(invoice_id, bool)
        or not isinstance(invoice_id, int)
        or invoice_id <= 0
        or invoice_id > 2**63 - 1
    ):
        raise ConflictError(
            "shortfall reference in the preview is malformed; regenerate the invoice"
        )
    number = require_text(invoice_number, field="invoice number", max_length=32).upper()
    invoice = conn.execute(
        "SELECT number, customer_id, status FROM invoices WHERE id = ?", (invoice_id,)
    ).fetchone()
    if invoice is None or str(invoice["number"]) != number:
        raise ConflictError(
            f"invoice {number} does not match the invoice being persisted; regenerate the invoice"
        )
    if invoice["status"] != "draft":
        raise ConflictError(
            f"invoice {number} is {invoice['status']}, not a draft being "
            "persisted; its shortfall cannot be claimed here"
        )
    invoice_customer_id = int(invoice["customer_id"])
    if customer_id is not None and customer_id != invoice_customer_id:
        raise ConflictError(
            f"invoice {number} belongs to another customer; its shortfall cannot be claimed here"
        )
    return number, invoice_customer_id


def _validate_ref(ref: object) -> tuple[int, str, int]:
    """Strict shape check for one preview shortfall reference."""
    if not isinstance(ref, dict):
        raise ConflictError(
            "shortfall reference in the preview is malformed; regenerate the invoice"
        )
    contract_id = ref.get("contract_id")
    month = ref.get("month")
    charge = ref.get("charge_cents")
    if (
        isinstance(contract_id, bool)
        or not isinstance(contract_id, int)
        or contract_id <= 0
        or contract_id > 2**63 - 1
        or not isinstance(month, str)
        or len(month) != 7
        or month[4] != "-"
        # ASCII digits only: int() and isdigit() accept other
        # scripts' digits, and a month spelled that way would be a
        # distinct link row for the same contract-month.
        or not month[:4].isascii()
        or not month[:4].isdigit()
        or not month[5:].isascii()
        or not month[5:].isdigit()
        or int(month[:4]) < 1
        or not 1 <= int(month[5:]) <= 12
        or isinstance(charge, bool)
        or not isinstance(charge, int)
        or charge <= 0
        or charge > 2**63 - 1
    ):
        raise ConflictError(
            "shortfall reference in the preview is malformed; regenerate the invoice"
        )
    return contract_id, month, charge
