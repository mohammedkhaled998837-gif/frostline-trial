"""Claiming settled shortfall fees onto an invoice.

The write half of :mod:`frostline.shortfall_billing`: linking the
priced contract-month fees from a billing preview to the invoice
being persisted, re-deriving every fee under the write lock and
refusing anything that moved. Split from the core module; the
names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.billing_charge_links import clear_stale_charge_link
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.shortfall_billing_schema import require_shortfall_billing_schema
from frostline.shortfall_billing_settled import _fee_report
from frostline.shortfall_billing_validation import _validate_claim_invoice, _validate_ref
from frostline.timeutil import now_ts, parse_date, today_utc
from frostline.validation import actor_name

_audit_invoice = audit.entity_recorder("invoice", "contract")


def claim_shortfall_charges(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    invoice_number: str,
    charges: list[dict[str, Any]],
    customer_id: int | None = None,
    actor: str | None = None,
) -> list[str]:
    """Link priced shortfall fees to the invoice being persisted.

    Invoice persistence calls this inside its transaction (nested
    blocks join it); a direct call opens its own write transaction
    so two concurrent claims serialize instead of colliding on the
    charge-once index. Any refusal rolls the claim back with it.
    """
    with db.transaction(conn):
        return _claim_in_transaction(
            conn,
            invoice_id=invoice_id,
            invoice_number=invoice_number,
            charges=charges,
            customer_id=customer_id,
            actor=actor,
        )


def _claim_in_transaction(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    invoice_number: str,
    charges: list[dict[str, Any]],
    customer_id: int | None = None,
    actor: str | None = None,
) -> list[str]:
    """Claim body; each fee is re-derived under the write lock.

    Contract still active or expired, month fully elapsed, same
    shortfall and charge, same customer, no active link to a live
    invoice. A stale link to a void invoice is released in passing.
    Returns the claimed ``CONTRACT:YYYY-MM`` labels.
    """
    if not isinstance(charges, list):
        raise ConflictError(
            "shortfall reference in the preview is malformed; regenerate the invoice"
        )
    if not charges:
        return []
    require_shortfall_billing_schema(conn)
    number, invoice_customer_id = _validate_claim_invoice(
        conn, invoice_id=invoice_id, invoice_number=invoice_number, customer_id=customer_id
    )
    claimed: list[str] = []
    seen: set[tuple[int, str]] = set()
    total = 0
    for ref in charges:
        contract_id, month, charge = _validate_ref(ref)
        if (contract_id, month) in seen:
            raise ConflictError(
                "contract-month appears twice in the preview; "
                "regenerate the invoice so it is charged once"
            )
        seen.add((contract_id, month))
        row = db.fetch_one(
            conn,
            "SELECT number, customer_id, status, valid_to FROM customer_contracts WHERE id = ?",
            (contract_id,),
        )
        if row is None:
            raise ConflictError(
                f"contract {ref.get('contract_number')} vanished while invoicing; "
                "regenerate the invoice"
            )
        if int(row["customer_id"]) != invoice_customer_id:
            raise ConflictError(
                f"contract {row['number']} does not belong to this "
                "invoice's customer; its shortfall cannot be claimed here"
            )
        try:
            report = _fee_report(conn, str(row["number"]), month)
        except (StateError, ValidationError) as exc:
            raise ConflictError(
                f"contract {row['number']} {month} shortfall changed while "
                f"invoicing ({exc}); regenerate the invoice so the price is current"
            ) from exc
        window_end = parse_date(str(report["window_end"]), field="window end")
        fee = report["shortfall_fee_cents"]
        if window_end >= today_utc() or fee is None or int(fee) != charge or int(fee) <= 0:
            raise ConflictError(
                f"contract {row['number']} {month} shortfall changed while "
                f"invoicing (fee now {fee}); regenerate the invoice so "
                "the price is current"
            )
        clear_stale_charge_link(
            conn,
            link_table="contract_shortfall_billing",
            key_clause="links.contract_id = ? AND links.month = ?",
            key_params=(contract_id, month),
            subject=f"contract {row['number']} {month} shortfall",
            invoice_number=number,
            actor=actor,
        )
        conn.execute(
            "INSERT INTO contract_shortfall_billing "
            "(contract_id, month, invoice_id, shortfall_unit_days, "
            "storage_rate_cents, fee_bps, charge_cents, billed_at, billed_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contract_id,
                month,
                invoice_id,
                int(report["shortfall_unit_days"]),
                int(report["storage_rate_cents_per_unit_day"] or 0),
                int(report["shortfall_fee_bps"]),
                int(fee),
                now_ts(),
                actor_name(actor),
            ),
        )
        claimed.append(f"{row['number']}:{month}")
        total += int(fee)
    _audit_invoice(
        conn, actor, "shortfall_billed", number, {"contract_months": claimed, "total_cents": total}
    )
    return claimed
