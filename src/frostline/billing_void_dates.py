"""When a void happened, for reports that must not rewrite a month.

New voids stamp ``voided_at`` on the invoice or credit note itself.
Rows voided before that column existed take the date from their
audit void line, which every void has always written. A void with
neither date cannot be placed in a month, so the expressions below
return NULL for it and callers leave such a document out entirely
rather than inventing a month for its reversal.
"""

from __future__ import annotations

from frostline.errors import ValidationError
from frostline.timeutil import now_ts, require_not_future


def void_moment(voided_at: str | None, *, issued_at: str, label: str, number: str) -> str:
    """The moment a void happens: now unless dated, never future,
    and never before the document it reverses was issued."""
    voided_ts = require_not_future(voided_at, field="voided at") if voided_at else now_ts()
    if issued_at and voided_ts[:10] < issued_at[:10]:
        raise ValidationError(
            f"{label} {number} was issued {issued_at[:10]}; "
            f"it cannot be voided on {voided_ts[:10]}, before it existed"
        )
    return voided_ts


# SQL expressions, not values: interpolate into a query whose FROM
# clause aliases the tables as ``invoices`` / ``credit_notes``.
INVOICE_VOIDED_AT_SQL = (
    "COALESCE(NULLIF(invoices.voided_at, ''), "
    "(SELECT MIN(audit_log.created_at) FROM audit_log "
    "WHERE audit_log.entity = 'invoice' "
    "AND audit_log.action = 'invoice.void' "
    "AND audit_log.entity_id = invoices.number))"
)

CREDIT_NOTE_VOIDED_AT_SQL = (
    "COALESCE(NULLIF(credit_notes.voided_at, ''), "
    "(SELECT MIN(audit_log.created_at) FROM audit_log "
    "WHERE audit_log.entity = 'credit_note' "
    "AND audit_log.action = 'credit_note.void' "
    "AND audit_log.entity_id = credit_notes.number))"
)
