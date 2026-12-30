"""Billing dock detention: who pays, charge once, release on void.

A completed appointment settles its detention at departure: started
minutes past the booked window end times the rate stored at booking
(see :func:`frostline.dock_reports.detention`, the one place that
arithmetic lives). This module turns those settled charges into
invoice lines, mirroring the tempering billing pattern with one
extra question tempering never faces: *who pays?* The carrier is
not a billing customer and the appointment names no customer, so
the payer is resolved in a fixed order:

1. an explicit operator assignment
   (``dock_detention_assignments``, set via
   :func:`assign_detention_customer`) -- contracts differ, and the
   operator's word is final;
2. otherwise the customer behind the appointment's reference, when
   the receipt or order it names exists locally;
3. otherwise nobody: the charge is unassigned. It is aged in the
   unbilled report and priced on no invoice until an assignment
   gives it a payer. Detention is never silently billed to a
   guessed customer.

Charge-once works exactly as for tempering jobs:
:func:`detention_charge_lines` is the read-only half billing
previews call (completed, positively charged, departed in period,
payer resolved, no active link to a live invoice -- a link to a
*void* invoice makes the charge billable again);
:func:`claim_detention_appointments` is the write half inside the
invoice-generation transaction, re-deriving minutes, charge, and
payer under the write lock and refusing anything that moved;
:func:`release_detention_appointments` is the explicit cleanup
after a void. Reassigning the payer is refused while a live
invoice holds the charge, for the same reason release is: the
money is already on someone's invoice.

Zero detention (departed inside the window, or a zero rate was
agreed) is not billable and never linked; previews count it so the
operator can see it was considered. Databases predating the dock
or detention tables price no detention lines at all, so storage
billing keeps working there.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.billing_charge_links import clear_stale_charge_link, release_charge_links
from frostline.detention_billing_schema import require_detention_billing_schema
from frostline.detention_billing_settled import _PAYER_ID, _PAYER_JOINS
from frostline.dock_reports import detention
from frostline.errors import ConflictError
from frostline.timeutil import now_ts
from frostline.validation import actor_name, require_positive_int, require_text

_audit_invoice = audit.entity_recorder("invoice", "dock")


def claim_detention_appointments(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    invoice_number: str,
    appointments: list[dict[str, Any]],
    customer_id: int | None = None,
    actor: str | None = None,
) -> list[str]:
    """Link priced detention charges to the invoice being persisted.

    Called inside the invoice-generation transaction; any refusal
    rolls the invoice back with it. Each appointment is re-read
    under the write lock: still completed, same derived minutes and
    charge, payer still this invoice's customer, no active link to
    a live invoice. A stale link to a void invoice is released in
    passing. Returns the claimed appointment numbers.
    """
    if not isinstance(appointments, list):
        raise ConflictError(
            "detention reference in the preview is malformed; regenerate the invoice"
        )
    if not appointments:
        return []
    require_detention_billing_schema(conn)
    clean_invoice_id = require_positive_int(invoice_id, field="invoice id")
    require_text(invoice_number, field="invoice number", max_length=32)
    claimed: list[str] = []
    seen_ids: set[int] = set()
    total = 0
    for ref in appointments:
        if not isinstance(ref, dict):
            raise ConflictError(
                "detention reference in the preview is malformed; regenerate the invoice"
            )
        raw_id = ref.get("appointment_id")
        raw_charge = ref.get("charge_cents")
        if (
            isinstance(raw_id, bool)
            or not isinstance(raw_id, int)
            or raw_id <= 0
            or isinstance(raw_charge, bool)
            or not isinstance(raw_charge, int)
            or raw_charge <= 0
        ):
            raise ConflictError(
                "detention reference in the preview is malformed; regenerate the invoice"
            )
        if raw_id in seen_ids:
            raise ConflictError(
                "detention appointment appears twice in the preview; "
                "regenerate the invoice so it is charged once"
            )
        seen_ids.add(raw_id)
        row = conn.execute(
            "SELECT appts.number, appts.status, appts.window_end, "  # noqa: S608
            "appts.departed_at, appts.detention_rate_cents_per_minute, "
            f"{_PAYER_ID} AS payer_id "
            "FROM dock_appointments appts "
            f"{_PAYER_JOINS} WHERE appts.id = ?",
            (raw_id,),
        ).fetchone()
        if row is None:
            raise ConflictError(
                f"dock appointment {ref.get('number')} vanished while invoicing; "
                "regenerate the invoice"
            )
        minutes, cents = detention(row)
        if row["status"] != "completed" or cents != raw_charge or cents <= 0:
            raise ConflictError(
                f"dock appointment {row['number']} detention changed while "
                f"invoicing (now {row['status']}, charge {cents}); "
                "regenerate the invoice so the price is current"
            )
        if customer_id is not None and row["payer_id"] != customer_id:
            raise ConflictError(
                f"dock appointment {row['number']} detention does not belong "
                "to this invoice's customer; it cannot be claimed here"
            )
        clear_stale_charge_link(
            conn,
            link_table="dock_detention_billing",
            key_clause="links.appointment_id = ?",
            key_params=(raw_id,),
            subject=f"dock appointment {row['number']} detention",
            invoice_number=invoice_number,
            actor=actor,
        )
        conn.execute(
            "INSERT INTO dock_detention_billing "
            "(appointment_id, invoice_id, detention_minutes, charge_cents, "
            "billed_at, billed_by) VALUES (?, ?, ?, ?, ?, ?)",
            (raw_id, clean_invoice_id, minutes, cents, now_ts(), actor_name(actor)),
        )
        claimed.append(str(row["number"]))
        total += cents
    _audit_invoice(
        conn,
        actor,
        "detention_billed",
        invoice_number,
        {"appointments": claimed, "total_cents": total},
    )
    return claimed


def release_detention_appointments(
    conn: sqlite3.Connection,
    *,
    invoice_number: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Release a void invoice's detention charges for rebilling.

    Explicit cleanup after a void; the next billing preview would
    pick the charges up anyway, but releasing now keeps the
    unbilled report honest in the meantime. A live invoice's
    charges are never released here -- void the invoice first.
    """
    require_detention_billing_schema(conn)
    return release_charge_links(
        conn,
        link_table="dock_detention_billing",
        charge_label="detention charges",
        released_key="released_appointments",
        audit_action="dock.detention_released",
        audit_detail_key="appointments",
        invoice_number=invoice_number,
        reason=reason,
        actor=actor,
    )


# Customer assignment, re-exported so callers keep one import;
# defined in detention_billing_assignment (split for size).
from frostline.detention_billing_assignment import (  # noqa: E402,F401
    _audit_appointment,
    assign_detention_customer,
)

# Read-only operator reports, re-exported so callers keep one
# import; defined in detention_billing_reports (500-line cap).
from frostline.detention_billing_reports import (  # noqa: E402
    billed_detention,
    preview_detention_billing,
    unbilled_detention,
)

# Settled-charge discovery, re-exported so callers keep one
# import; defined in detention_billing_settled.
from frostline.detention_billing_settled import (  # noqa: E402
    _settled_rows,  # noqa: F401
    detention_charge_lines,
)

__all__ = [
    "assign_detention_customer",
    "billed_detention",
    "claim_detention_appointments",
    "detention_charge_lines",
    "preview_detention_billing",
    "release_detention_appointments",
    "unbilled_detention",
]
