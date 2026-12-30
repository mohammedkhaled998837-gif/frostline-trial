"""Price-change proration and the recurring billing run.

``preview_charges_prorated`` prices a period segment by segment
across rate-card changes; it lives in ``billing_extras_runs_preview``
(split for size) and is re-exported below. ``generate_invoice_prorated``
persists that preview as a draft invoice with the same guards as the
plain generator. Segment splitting and the whole-period helpers live
in ``billing_proration`` and the month-end run in ``billing_run``;
both are re-exported below so callers see one module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import billing, billing_invoices, db
from frostline.billing_invoice_store import (
    persist_draft_invoice,
    require_billable_no_overlap,
)
from frostline.billing_rates import require_period_ended


def generate_invoice_prorated(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
    force: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Build a draft invoice priced across mid-period card changes.

    Same guards as ``billing_invoices.generate_invoice``: no overlap
    with a live invoice and no empty period, unless ``force``; and
    only a finished period, ``force`` included.
    """
    require_period_ended(period_start, period_end, max_days=None)
    # Pricing, overlap guard, and persistence in one transaction, as
    # in the plain generator: otherwise concurrent runs double-bill.
    with db.transaction(conn):
        customer = billing.get_customer(conn, customer_code)
        preview = preview_charges_prorated(
            conn, customer_code=customer_code, period_start=period_start, period_end=period_end
        )
        require_billable_no_overlap(conn, customer, preview, force=force)
        settings = [("invoice:{number}:prorated", "1")]
        if preview["tax_rate_bps"] is not None:
            settings.append(("invoice:{number}:tax_rate_bps", str(preview["tax_rate_bps"])))
        number = persist_draft_invoice(
            conn,
            customer=customer,
            preview=preview,
            settings=settings,
            audit_action="invoice.generate_prorated",
            audit_detail={
                "customer_code": customer["code"],
                "period_start": preview["period_start"],
                "period_end": preview["period_end"],
                "total_cents": preview["total_cents"],
                "segments": len(preview["segments"]),
            },
            actor=actor,
        )
    result = billing_invoices.get_invoice(conn, number)
    result["prorated"] = preview["prorated"]
    result["segments"] = preview["segments"]
    return result


# The prorated preview lives in billing_extras_runs_preview, segment
# helpers in billing_proration, and the month-end run in billing_run
# (split for size); re-exported here so callers see one
# billing-extras module.
from frostline.billing_extras_runs_preview import (  # noqa: E402
    preview_charges_prorated as preview_charges_prorated,  # noqa: PLC0414
)
from frostline.billing_proration import _minimum_top_up as _minimum_top_up  # noqa: E402, PLC0414
from frostline.billing_proration import (  # noqa: E402
    _segment_boundaries as _segment_boundaries,  # noqa: PLC0414
)
from frostline.billing_proration import _segments as _segments  # noqa: E402, PLC0414
from frostline.billing_proration import _shortfall_fixed as _shortfall_fixed  # noqa: E402, PLC0414
from frostline.billing_run import billing_run as billing_run  # noqa: E402, PLC0414
