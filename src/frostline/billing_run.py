"""The recurring month-end billing run.

Split from ``billing_extras_runs`` (prorated pricing) at the
500-line cap; ``billing_extras_runs`` re-exports ``billing_run``
so callers keep one import. Every active customer is invoiced for
the period with a per-customer outcome instead of one failure
aborting the run.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, billing, billing_invoices, db
from frostline.billing_rates import require_period_ended
from frostline.errors import ConflictError, FrostlineError, StateError
from frostline.money import format_money
from frostline.timeutil import format_date

_audit = audit.entity_recorder("billing_run", "billing")


def _issue_generated(
    conn: sqlite3.Connection, invoice: dict[str, Any], *, actor: str | None
) -> tuple[dict[str, Any], str, str]:
    """Issue a just-generated draft; refusal reports, never aborts.

    The draft has committed; a concurrent void/adjustment can still
    refuse the issue step, and that must not kill the run half-way
    through with earlier invoices already committed.
    """
    try:
        issued = billing_invoices.issue_invoice(conn, str(invoice["number"]), actor=actor)
    except FrostlineError as exc:
        return invoice, str(invoice["status"]), f"generated as draft; issue refused: {exc}"
    return issued, str(issued["status"]), ""


def billing_run(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
    dry_run: bool = False,
    prorated: bool = False,
    issue: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Invoice every active customer for a period, month-end style.

    Each customer gets an outcome instead of the run dying on the
    first problem: ``generated`` (or ``would_generate`` on a dry
    run), ``skipped_no_activity``, ``skipped_overlap``,
    ``skipped_inactive`` for suspended/closed customers, or
    ``error`` with the message (a missing rate card, say). With
    ``issue=True`` generated drafts are issued immediately; the due
    date follows each customer's billing terms as usual. A period
    that is not finished yet refuses the whole run, dry runs
    included: an invoice is only for a finished period.
    """
    # Imported here, not at module level: billing_extras_runs
    # re-exports billing_run, so a top-level import would cycle.
    from frostline.billing_extras_runs import (  # noqa: PLC0415
        generate_invoice_prorated,
        preview_charges_prorated,
    )

    start, end = require_period_ended(period_start, period_end, max_days=None)
    customers = conn.execute("SELECT code, status FROM customers ORDER BY code").fetchall()
    outcomes: list[dict[str, Any]] = []
    for customer in customers:
        code = str(customer["code"])
        if customer["status"] != "active":
            outcomes.append(
                {
                    "customer_code": code,
                    "outcome": "skipped_inactive",
                    "detail": f"customer is {customer['status']}",
                }
            )
            continue
        try:
            preview = (
                preview_charges_prorated(
                    conn,
                    customer_code=code,
                    period_start=format_date(start),
                    period_end=format_date(end),
                )
                if prorated
                else billing.preview_charges(
                    conn,
                    customer_code=code,
                    period_start=format_date(start),
                    period_end=format_date(end),
                )
            )
        except StateError as exc:
            outcomes.append({"customer_code": code, "outcome": "error", "detail": str(exc)})
            continue
        if not preview["lines"]:
            outcomes.append(
                {
                    "customer_code": code,
                    "outcome": "skipped_no_activity",
                    "detail": "nothing billable in the period",
                }
            )
            continue
        if dry_run:
            outcomes.append(
                {
                    "customer_code": code,
                    "outcome": "would_generate",
                    "total_cents": preview["total_cents"],
                    "total_display": preview["total_display"],
                }
            )
            continue
        try:
            invoice = (
                generate_invoice_prorated(
                    conn,
                    customer_code=code,
                    period_start=format_date(start),
                    period_end=format_date(end),
                    actor=actor,
                )
                if prorated
                else billing_invoices.generate_invoice(
                    conn,
                    customer_code=code,
                    period_start=format_date(start),
                    period_end=format_date(end),
                    actor=actor,
                )
            )
        except ConflictError as exc:
            outcomes.append(
                {"customer_code": code, "outcome": "skipped_overlap", "detail": str(exc)}
            )
            continue
        except FrostlineError as exc:
            outcomes.append({"customer_code": code, "outcome": "error", "detail": str(exc)})
            continue
        status = str(invoice["status"])
        detail = ""
        if issue:
            invoice, status, detail = _issue_generated(conn, invoice, actor=actor)
        outcome: dict[str, Any] = {
            "customer_code": code,
            "outcome": "generated",
            "invoice_number": invoice["number"],
            "invoice_status": status,
            "total_cents": invoice["total_cents"],
            "total_display": invoice["total_display"],
        }
        if detail:
            outcome["detail"] = detail
        outcomes.append(outcome)
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[str(outcome["outcome"])] = counts.get(str(outcome["outcome"]), 0) + 1
    generated_total = sum(
        int(o["total_cents"]) for o in outcomes if o["outcome"] in ("generated", "would_generate")
    )
    if not dry_run:
        with db.transaction(conn):
            _audit(
                conn,
                actor,
                "run",
                f"{format_date(start)}..{format_date(end)}",
                {
                    "counts": counts,
                    "generated_total_cents": generated_total,
                    "prorated": prorated,
                    "issue": issue,
                },
            )
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "dry_run": dry_run,
        "prorated": prorated,
        "issue": issue,
        "counts": counts,
        "generated_total_cents": generated_total,
        "generated_total_display": format_money(generated_total),
        "outcomes": outcomes,
    }
