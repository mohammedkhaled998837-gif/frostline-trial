"""Shared charge-once link mechanics for fixed charges.

Tempering jobs, dock detention, and contract shortfall months all
settle an exact charge and are then billed exactly once through a
link table (``tempering_job_billing`` / ``dock_detention_billing``
/ ``contract_shortfall_billing``): a link ties the charged document
to the invoice that charged it, a partial unique index allows at
most one active link, voiding the invoice makes the charge
billable again, and an explicit release cleans the stale link up.
That release was written once per domain; it lives here now,
parameterised by the table, document, label, and ordering, so the
domains cannot drift apart on what "released" means. (The
``invoice_lines`` rebuild the migrations run lives in
``billing_schema_common``, a leaf module the migrations can import
without a cycle.)

The read-only billed listing and aging buckets live in
``billing_charge_links_listing`` and are re-exported here.

Table names and SQL fragments are interpolated into SQL, so they
are checked against the known link shapes; anything else is a
programming error, not operator input.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text, require_text

# link table -> (document table, document foreign key, label SQL, order SQL)
# The label is what release reports and audits name: a document
# number for jobs/appointments, ``CONTRACT:YYYY-MM`` for shortfall.
_LINK_SHAPES: dict[str, tuple[str, str, str, str]] = {
    "tempering_job_billing": (
        "tempering_jobs",
        "job_id",
        "docs.number",
        "docs.finished_at, docs.id",
    ),
    "dock_detention_billing": (
        "dock_appointments",
        "appointment_id",
        "docs.number",
        "docs.departed_at, docs.id",
    ),
    "contract_shortfall_billing": (
        "customer_contracts",
        "contract_id",
        "docs.number || ':' || links.month",
        "links.month, links.id",
    ),
}


def clear_stale_charge_link(
    conn: sqlite3.Connection,
    *,
    link_table: str,
    key_clause: str,
    key_params: tuple[object, ...],
    subject: str,
    invoice_number: str,
    actor: str | None = None,
) -> None:
    """Refuse a second live claim; release a void invoice's stale link.

    The claim half of charge-once, inside the caller's transaction
    just before the domain inserts its new link: an active link on
    a live invoice is a double charge and conflicts, while a link
    left by a voided invoice is released here so the rebill can
    proceed. ``key_clause`` names the charged document (fixed SQL
    from the domain, never operator input).
    """
    if link_table not in _LINK_SHAPES:
        raise ValidationError(f"unknown charge link table {link_table!r}")
    active = conn.execute(
        "SELECT links.id, invoices.number AS invoice_number, invoices.status "  # noqa: S608
        f"FROM {link_table} links "
        "JOIN invoices ON invoices.id = links.invoice_id "
        f"WHERE {key_clause} AND links.released_at = ''",
        key_params,
    ).fetchone()
    if active is None:
        return
    if active["status"] != "void":
        raise ConflictError(
            f"{subject} is already billed on invoice "
            f"{active['invoice_number']}; it cannot be charged twice"
        )
    conn.execute(
        f"UPDATE {link_table} SET released_at = ?, released_by = ?, "  # noqa: S608
        "release_reason = ? WHERE id = ?",
        (
            now_ts(),
            actor_name(actor),
            f"invoice {active['invoice_number']} voided; rebilled on {invoice_number}",
            int(active["id"]),
        ),
    )


def release_charge_links(
    conn: sqlite3.Connection,
    *,
    link_table: str,
    charge_label: str,
    released_key: str,
    audit_action: str,
    audit_detail_key: str,
    invoice_number: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Release a void invoice's charge links for rebilling.

    Explicit cleanup after a void; the next billing preview would
    pick the charges up anyway, but releasing now keeps the
    unbilled report honest in the meantime. A live invoice's
    charges are never released here -- void the invoice first.
    The caller checks its schema is present before delegating.
    """
    document_table, document_fk, label_sql, order_sql = _LINK_SHAPES[link_table]
    number = require_text(invoice_number, field="invoice number", max_length=32).upper()
    note = optional_text(reason, field="release reason", max_length=200)
    with db.transaction(conn):
        invoice = conn.execute(
            "SELECT id, number, status FROM invoices WHERE number = ?", (number,)
        ).fetchone()
        if invoice is None:
            raise NotFoundError("invoice", number)
        links = conn.execute(
            f"SELECT links.id, links.charge_cents, {label_sql} AS document_number "  # noqa: S608
            f"FROM {link_table} links "
            f"JOIN {document_table} docs ON docs.id = links.{document_fk} "
            "WHERE links.invoice_id = ? AND links.released_at = '' "
            f"ORDER BY {order_sql}",
            (int(invoice["id"]),),
        ).fetchall()
        if links and invoice["status"] != "void":
            raise StateError(
                f"invoice {number} is {invoice['status']}; {charge_label} "
                "are released only after the invoice is voided, otherwise "
                "they could be charged twice"
            )
        released = [str(link["document_number"]) for link in links]
        total = sum(int(link["charge_cents"]) for link in links)
        for link in links:
            conn.execute(
                f"UPDATE {link_table} SET released_at = ?, released_by = ?, "  # noqa: S608
                "release_reason = ? WHERE id = ?",
                (
                    now_ts(),
                    actor_name(actor),
                    note or f"invoice {number} voided",
                    int(link["id"]),
                ),
            )
        if released:
            audit.record(
                conn,
                actor=actor,
                action=audit_action,
                entity="invoice",
                entity_id=number,
                detail={audit_detail_key: released, "total_cents": total, "reason": note},
            )
    return {
        "invoice_number": number,
        "invoice_status": str(invoice["status"]),
        released_key: released,
        "released_count": len(released),
        "total_cents": total,
        "total_display": format_money(total),
    }


# The billed listing and aging buckets live in
# ``billing_charge_links_listing`` (split for size); re-exported
# here so callers see one charge-links module.
from frostline.billing_charge_links_listing import Aging as Aging  # noqa: E402, PLC0414
from frostline.billing_charge_links_listing import (  # noqa: E402
    BilledLinksKwargs as BilledLinksKwargs,  # noqa: PLC0414
)
from frostline.billing_charge_links_listing import (  # noqa: E402
    billed_charge_links as billed_charge_links,  # noqa: PLC0414
)
