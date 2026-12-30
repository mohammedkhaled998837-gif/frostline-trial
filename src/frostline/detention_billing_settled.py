"""Settled detention charges: payer resolution and charge lines.

The read-only half of detention billing, split from
:mod:`frostline.detention_billing`: which completed appointments
have positively charged, unclaimed detention, who pays for each
(explicit assignment first, then the customer behind the
receipt/order reference, else nobody), and the invoice lines
those charges price as. The write half -- assignment, claim,
release -- stays in ``detention_billing``, which re-exports
:func:`detention_charge_lines` so callers keep one import; the
reports module imports the settled rows from here directly.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.billing_period_carry import append_charge_period_clause
from frostline.detention_billing_schema import detention_billing_present
from frostline.dock_reports import detention

# Payer resolution, in SQL so previews and claims agree by
# construction: explicit assignment first, then the customer behind
# the receipt/order reference, else NULL (unassigned).
_PAYER_JOINS = """
    LEFT JOIN dock_detention_assignments assign
        ON assign.appointment_id = appts.id
    LEFT JOIN receipts
        ON appts.reference_kind = 'receipt'
       AND receipts.reference = appts.reference_code
    LEFT JOIN orders
        ON appts.reference_kind = 'order'
       AND orders.reference = appts.reference_code
"""
_PAYER_ID = "COALESCE(assign.customer_id, receipts.customer_id, orders.customer_id)"
_PAYER_SOURCE = """
    CASE WHEN assign.customer_id IS NOT NULL THEN 'assigned'
         WHEN receipts.customer_id IS NOT NULL THEN 'receipt'
         WHEN orders.customer_id IS NOT NULL THEN 'order'
         ELSE '' END
"""

# Settled and not already charged on a live invoice. The void case
# is deliberately billable again; draft included holds the claim,
# since the draft already prices the charge.
_SETTLED_UNCHARGED = """
    appts.status = 'completed'
    AND appts.departed_at <> ''
    AND appts.detention_rate_cents_per_minute > 0
    AND NOT EXISTS (
        SELECT 1 FROM dock_detention_billing links
        JOIN invoices ON invoices.id = links.invoice_id
        WHERE links.appointment_id = appts.id
          AND links.released_at = ''
          AND invoices.status != 'void'
    )
"""


def _settled_rows(
    conn: sqlite3.Connection,
    *,
    customer_id: int | None,
    period_start: date | None,
    period_end: date | None,
    unassigned_only: bool = False,
) -> list[dict[str, Any]]:
    """Settled, uncharged appointments with positive detention.

    Minutes and cents come from :func:`dock_reports.detention`, so
    the billed arithmetic can never drift from the reported one;
    the positive-charge filter therefore happens here, not in SQL.
    A charge belongs to its own period and carries forward only
    from a period already invoiced for its payer: late paperwork
    typed into a billed period reaches the next invoice instead of
    being stranded, while a charge from a period never invoiced
    waits for that period. The claim link charges it exactly once.
    """
    clauses = [_SETTLED_UNCHARGED]
    params: list[object] = []
    if unassigned_only:
        clauses.append(f"{_PAYER_ID} IS NULL")
    elif customer_id is not None:
        clauses.append(f"{_PAYER_ID} = ?")
        params.append(customer_id)
    append_charge_period_clause(
        clauses,
        params,
        "substr(appts.departed_at, 1, 10)",
        _PAYER_ID,
        period_start=period_start,
        period_end=period_end,
    )
    rows = conn.execute(
        "SELECT appts.id, appts.number, appts.kind, appts.window_end, "  # noqa: S608
        "appts.departed_at, appts.detention_rate_cents_per_minute, "
        "appts.reference_kind, appts.reference_code, "
        "carriers.code AS carrier_code, "
        f"{_PAYER_ID} AS payer_id, {_PAYER_SOURCE} AS payer_source, "
        "payers.code AS payer_code "
        "FROM dock_appointments appts "
        "JOIN dock_carriers carriers ON carriers.id = appts.carrier_id "
        f"{_PAYER_JOINS} "
        f"LEFT JOIN customers payers ON payers.id = {_PAYER_ID} "
        f"WHERE {' AND '.join(clauses)} "  # fixed clauses, bound params
        "ORDER BY appts.departed_at, appts.id",
        params,
    ).fetchall()
    settled: list[dict[str, Any]] = []
    for row in rows:
        minutes, cents = detention(row)
        if cents <= 0:
            continue
        entry = {key: row[key] for key in row.keys()}  # noqa: SIM118 - sqlite Row
        entry["detention_minutes"] = minutes
        entry["charge_cents"] = cents
        settled.append(entry)
    return settled


def _charge_line(entry: dict[str, Any]) -> dict[str, Any]:
    """One invoice line per appointment: minutes x the booked rate."""
    return {
        "kind": "detention",
        "description": (
            f"Dock detention {entry['number']} "
            f"(carrier {entry['carrier_code']}, "
            f"{entry['detention_minutes']} min past window, "
            f"departed {str(entry['departed_at'])[:10]})"
        ),
        "qty_units": int(entry["detention_minutes"]),
        "unit_cents": int(entry["detention_rate_cents_per_minute"]),
        "amount_cents": int(entry["charge_cents"]),
    }


def detention_charge_lines(
    conn: sqlite3.Connection,
    *,
    customer_id: int,
    period_start: date,
    period_end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Invoice lines plus appointment references for a billing preview.

    Read-only and safe on a pre-dock database (returns empty). The
    references travel inside the preview dict so the claim step
    knows exactly which appointments the priced lines belong to.
    """
    if not detention_billing_present(conn):
        return [], []
    entries = _settled_rows(
        conn, customer_id=customer_id, period_start=period_start, period_end=period_end
    )
    lines = [_charge_line(entry) for entry in entries]
    appointments = [
        {
            "appointment_id": int(entry["id"]),
            "number": str(entry["number"]),
            "detention_minutes": int(entry["detention_minutes"]),
            "charge_cents": int(entry["charge_cents"]),
            "departed_at": str(entry["departed_at"]),
        }
        for entry in entries
    ]
    return lines, appointments
