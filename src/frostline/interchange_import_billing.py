"""Shared charge-once billing-link helpers for snapshot import.

Tempering jobs, dock detention, and contract shortfall months are
billed exactly once through a link table; importing a link means
the same thing in each domain: the invoice already exists for the
charged customer and carries the matching line at the exact
charge, an identical re-import converges, an active link may gain
its release, and a second active link is refused typed. That
machinery lives here so the three handlers cannot drift apart.
"""

from __future__ import annotations

from typing import Any

from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _field_upsert,
    _opt_timestamp,
    _text,
)
from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import normalize_ts
from frostline.validation import actor_name, optional_text, require_code

# Field tail every charge-once link table shares, after its own
# measured columns: the charge, its claim stamps, and the release.
_BILLING_LINK_TAIL = (
    "charge_cents",
    "billed_at",
    "billed_by",
    "released_at",
    "released_by",
    "release_reason",
)


def _link_invoice(
    imp: Any, row: dict[str, Any], *, customer_id: int, owner_phrase: str
) -> tuple[Any, str]:
    """The pre-existing invoice a billing link names, customer-checked.

    Invoices are not snapshot entities: a charge-once link imports
    only onto an invoice that already exists and belongs to the
    customer the charge was billed to.
    """
    invoice_number = require_code(_text(row, "invoice_number"), field="invoice_number")
    invoice = _existing_row(imp.conn, "invoices", "number", invoice_number)
    if invoice is None:
        raise NotFoundError("invoice", invoice_number)
    if int(invoice["customer_id"]) != customer_id:
        raise ValidationError(
            f"invoice {invoice_number} belongs to another customer, not {owner_phrase}"
        )
    return invoice, invoice_number


def _require_charge_line(
    imp: Any,
    *,
    invoice_id: int,
    invoice_number: str,
    kind: str,
    charge: int,
    owner_phrase: str,
) -> None:
    """The invoice must carry the matching line at the exact charge."""
    line = imp.conn.execute(
        "SELECT id FROM invoice_lines WHERE invoice_id = ? "
        "AND kind = ? AND amount_cents = ? LIMIT 1",
        (invoice_id, kind, charge),
    ).fetchone()
    if line is None:
        raise ValidationError(
            f"invoice {invoice_number} carries no {kind} line "
            f"for the {charge}-cent charge of {owner_phrase}"
        )


def _billed_tail(
    row: dict[str, Any], *, billed_at: str | None = None
) -> tuple[str, str, str, str, str]:
    """Claim/release stamps closing a billing link's values.

    A release needs both its stamp and a reason; an active link
    carries neither. ``billed_at`` is passed when the handler
    already validated it against its own settlement rules.
    """
    released_at = _opt_timestamp(row, "released_at")
    release_reason = optional_text(
        _text(row, "release_reason"), field="release_reason", max_length=2000
    )
    if bool(released_at) != bool(release_reason):
        raise ValidationError("a released billing link needs both released_at and a reason")
    return (
        billed_at
        if billed_at is not None
        else normalize_ts(_text(row, "billed_at"), field="billed_at"),
        actor_name(_text(row, "billed_by", default="operator")),
        released_at,
        actor_name(_text(row, "released_by")) if released_at else "",
        release_reason,
    )


def _import_billing_link(
    imp: Any,
    *,
    table: str,
    key: str,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
    insert_prefix: tuple[str, ...],
    prefix_values: tuple[Any, ...],
    existing_where: str,
    existing_params: tuple[Any, ...],
    active_where: str,
    active_params: tuple[Any, ...],
    conflict_phrase: str,
    history_label: str,
) -> None:
    """Upsert one charge-once billing link, history-guarded.

    An identical re-import converges; the one legitimate
    progression is an active link gaining its release with every
    claim-time value intact; a second active link for the same
    charge is refused typed instead of hitting the partial unique
    index. The WHERE fragments are fixed handler SQL with bound
    parameters, never document input.
    """
    table = sql_identifier(table, field="table")
    released_index = fields.index("released_at")
    existing_row = imp.conn.execute(
        f"SELECT * FROM {table} WHERE {existing_where}",  # noqa: S608
        existing_params,
    ).fetchone()
    existing = int(existing_row["id"]) if existing_row is not None else None
    if not values[released_index]:
        active = imp.conn.execute(
            f"SELECT i.number FROM {table} b "  # noqa: S608
            "JOIN invoices i ON i.id = b.invoice_id "
            f"WHERE {active_where} AND b.released_at = '' "
            "AND b.invoice_id != ? LIMIT 1",
            active_params,
        ).fetchone()
        if active is not None:
            raise ConflictError(
                f"{conflict_phrase} to invoice {active['number']}; "
                "release it before importing another"
            )

    def before_update() -> None:
        current = tuple(existing_row[field] for field in fields)
        if values == current:
            return
        if (
            not current[released_index]
            and values[:released_index] == current[:released_index]
            and values[released_index]
        ):
            return
        raise StateError(f"{history_label} is recorded history; snapshot import cannot rewrite it")

    _field_upsert(
        imp,
        table,
        key,
        existing,
        table=table,
        fields=fields,
        values=values,
        insert_prefix=insert_prefix,
        insert_values=(*prefix_values, *values),
        before_update=before_update,
    )
