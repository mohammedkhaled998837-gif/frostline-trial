"""Billing links for tempering jobs: claim, release, inspect.

Split from ``tempering_billing``: that module keeps the billable
selection and the operator preview/reports, while the link
lifecycle -- claiming priced jobs for the invoice being persisted,
releasing a void invoice's jobs for rebilling, and listing the
links for inspection -- lives here. ``tempering_billing``
re-exports these names, so existing imports keep working.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline import audit
from frostline.billing_charge_links import (
    BilledLinksKwargs,
    billed_charge_links,
    clear_stale_charge_link,
    release_charge_links,
)
from frostline.errors import ConflictError
from frostline.tempering_billing_schema import require_tempering_billing_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name

if TYPE_CHECKING:
    from typing_extensions import Unpack


def claim_tempering_jobs(
    conn: sqlite3.Connection,
    *,
    invoice_id: int,
    invoice_number: str,
    jobs: list[dict[str, Any]],
    customer_id: int | None = None,
    actor: str | None = None,
) -> list[str]:
    """Link priced jobs to the invoice being persisted.

    Called inside the invoice-generation transaction; any refusal
    rolls the invoice back with it. Each job is re-read under the
    write lock: it must still be completed at the priced charge
    and hold no active link to a live invoice. A stale link to a
    void invoice is released in passing, with the reason recorded.
    Returns the claimed job numbers.
    """
    if not jobs:
        return []
    require_tempering_billing_schema(conn)
    claimed: list[str] = []
    total = 0
    for job in jobs:
        raw_id = job.get("job_id")
        raw_charge = job.get("charge_cents")
        if (
            isinstance(raw_id, bool)
            or not isinstance(raw_id, int)
            or isinstance(raw_charge, bool)
            or not isinstance(raw_charge, int)
        ):
            raise ConflictError(
                "tempering job reference in the preview is malformed; regenerate the invoice"
            )
        job_id = raw_id
        row = conn.execute(
            "SELECT number, status, charge_cents, customer_id FROM tempering_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise ConflictError(
                f"tempering job {job['number']} vanished while invoicing; regenerate the invoice"
            )
        if customer_id is not None and int(row["customer_id"]) != customer_id:
            raise ConflictError(
                f"tempering job {row['number']} belongs to another customer; "
                "it cannot be claimed on this invoice"
            )
        if row["status"] != "completed" or int(row["charge_cents"] or 0) != int(
            job["charge_cents"]
        ):
            raise ConflictError(
                f"tempering job {row['number']} changed while invoicing "
                f"(now {row['status']}, charge {row['charge_cents']}); "
                "regenerate the invoice so the price is current"
            )
        clear_stale_charge_link(
            conn,
            link_table="tempering_job_billing",
            key_clause="links.job_id = ?",
            key_params=(job_id,),
            subject=f"tempering job {row['number']}",
            invoice_number=invoice_number,
            actor=actor,
        )
        conn.execute(
            "INSERT INTO tempering_job_billing "
            "(job_id, invoice_id, charge_cents, billed_at, billed_by) "
            "VALUES (?, ?, ?, ?, ?)",
            (job_id, invoice_id, int(job["charge_cents"]), now_ts(), actor_name(actor)),
        )
        claimed.append(str(row["number"]))
        total += int(job["charge_cents"])
    audit.record(
        conn,
        actor=actor,
        action="tempering.billed",
        entity="invoice",
        entity_id=invoice_number,
        detail={"jobs": claimed, "total_cents": total},
    )
    return claimed


def release_tempering_jobs(
    conn: sqlite3.Connection,
    *,
    invoice_number: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Release a void invoice's tempering jobs for rebilling.

    Explicit cleanup after a void; the next billing preview would
    pick the jobs up anyway, but releasing now keeps the unbilled
    report honest in the meantime. A live invoice's jobs are never
    released here -- void the invoice first.
    """
    require_tempering_billing_schema(conn)
    return release_charge_links(
        conn,
        link_table="tempering_job_billing",
        charge_label="tempering jobs",
        released_key="released_jobs",
        audit_action="tempering.billing_released",
        audit_detail_key="jobs",
        invoice_number=invoice_number,
        reason=reason,
        actor=actor,
    )


def billed_tempering_jobs(
    conn: sqlite3.Connection, **kwargs: Unpack[BilledLinksKwargs]
) -> list[dict[str, Any]]:
    """Billing links, newest claim first, for operator inspection."""
    require_tempering_billing_schema(conn)
    return billed_charge_links(
        conn,
        select_sql=(
            "SELECT jobs.number AS job_number, jobs.kind, jobs.finished_at, "
            "customers.code AS customer_code, invoices.number AS invoice_number, "
            "invoices.status AS invoice_status, links.charge_cents, links.billed_at, "
            "links.billed_by, links.released_at, links.release_reason"
        ),
        from_sql=(
            "FROM tempering_job_billing links "
            "JOIN tempering_jobs jobs ON jobs.id = links.job_id "
            "JOIN customers ON customers.id = jobs.customer_id "
            "JOIN invoices ON invoices.id = links.invoice_id"
        ),
        customer_clause="jobs.customer_id = ?",
        **kwargs,
    )
