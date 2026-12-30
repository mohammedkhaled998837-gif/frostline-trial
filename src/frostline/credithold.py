"""Customer credit holds: who must not take new work on credit.

A credit hold is the register entry behind a simple operator
question -- may this customer order on credit today? Placing a
hold records why (overdue invoices, a bounced payment, a limit
review), an optional note, and the amount at risk in exact cents.
At most one hold per customer is ``active``; placing a second is
a conflict naming the hold already in force. Releasing keeps the
row for history, with who released it and why, and frees the
customer for a later hold. A released hold cannot change.

The customer is keyed by code text. When the customer register
exists the customer must be real (duplicate twins, a
non-canonical register code, and unknown statuses fail closed);
a closed customer takes no new hold, while rewording or
releasing an existing one stays open as history-keeping.
Releasing an orphan hold -- one whose customer the register
does not hold -- also stays open, as the repair path. Order
services enforce the register through
:func:`refuse_if_on_credit_hold`; a database from before the
credit-holds migration has no table and trades as before, while
corrupt stored holds fail closed rather than vanishing.

Every stored row is judged fail-closed before it is shown or
acted on: canonical customer code, reason, note, exposure,
actors, and stamps, with the release stamps agreeing with the
last update (releasing stamps both in one write, and a released
hold cannot change afterwards). Two active holds for one customer
are likewise incoherent, because placing refuses that shape and
only a hand-restored row can make it.

The mechanics live in the shared hold-register head; this
module spells only the exposure field the category/severity
registers do not carry.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, holds_operations
from frostline.credithold_common import (
    FIELDS,
    _clean_exposure,
    _clean_id,
    _clean_note,
    _clean_reason,
    _present,
)
from frostline.credithold_schema import credithold_present, require_credithold_schema
from frostline.errors import StateError
from frostline.holds_common import MAX_NOTE, MAX_REASON, STATUSES
from frostline.holidaypack_common import clean_actor
from frostline.validation import require_choice, require_code, require_pagination

Connection = sqlite3.Connection
_audit = audit.entity_recorder("customer_credit_hold", "credit_hold")

__all__ = [
    "FIELDS",
    "MAX_NOTE",
    "MAX_REASON",
    "STATUSES",
    "check_credit_hold",
    "get_hold",
    "list_holds",
    "place_hold",
    "refuse_if_on_credit_hold",
    "release_hold",
    "update_hold",
]

_SPEC = holds_operations.HoldRegisterHead(
    table="customer_credit_holds",
    code_field="customer_code",
    label="customer credit hold",
    key_noun="customer",
    register_noun="customer",
    hold_kind="credit",
    register_table="customers",
    register_statuses=("active", "suspended", "closed"),
    blocked_status="closed",
    blocked_phrase="credit hold",
    judge_all_rows=True,
    require_schema=require_credithold_schema,
    schema_present=credithold_present,
    present=_present,
    clean_note=_clean_note,
    clean_id=_clean_id,
    audit=_audit,
)


def refuse_if_on_credit_hold(conn: Connection, customer_code: str) -> None:
    """Refuse new credit work for a customer with an active hold.

    For order services to call inside their transaction. A
    database from before the credit-holds migration has no table
    and trades as before; when the table exists its rows are
    judged fail-closed, so a corrupt stored hold blocks rather
    than vanishing. The customer code is judged and canonicalised
    here, so a lookalike spelling cannot slip past the register.
    """
    cleaned = require_code(customer_code, field="customer code")
    if not credithold_present(conn):
        return
    active = holds_operations.active_hold(_SPEC, conn, cleaned)
    if active is not None:
        raise StateError(
            f"customer {cleaned} is on credit hold since {active['created_at']} "
            f"({active['reason']}); it takes no new work on credit"
        )


def place_hold(
    conn: Connection,
    customer_code: str,
    reason: str,
    *,
    note: str | None = None,
    exposure_cents: int = 0,
    actor: str | None = None,
) -> dict[str, Any]:
    """Place a credit hold on one customer (see module docstring)."""
    require_credithold_schema(conn)
    cleaned_customer = require_code(customer_code, field="customer code")
    cleaned = {
        "reason": _clean_reason(reason),
        "note": _clean_note(note),
        "exposure_cents": _clean_exposure(exposure_cents),
    }
    cleaned_actor = clean_actor(actor)
    return holds_operations.place_head(_SPEC, conn, cleaned_customer, cleaned, cleaned_actor)


def get_hold(conn: Connection, hold_id: int) -> dict[str, Any]:
    """One credit hold by id, whatever its status."""
    return holds_operations.get_hold(_SPEC, conn, hold_id)


def list_holds(
    conn: Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Holds newest first, filtered; filters judged before stored rows."""
    require_credithold_schema(conn)
    require_pagination(limit, offset)
    cleaned_customer = (
        require_code(customer_code, field="customer code") if customer_code is not None else None
    )
    cleaned_status = (
        require_choice(status, STATUSES, field="credit hold status") if status is not None else None
    )
    shown = holds_operations.judged_holds(_SPEC, conn)
    kept = [
        hold
        for hold in shown
        if (cleaned_customer is None or hold["customer_code"] == cleaned_customer)
        and (cleaned_status is None or hold["status"] == cleaned_status)
    ]
    return kept[offset : offset + limit]


def update_hold(
    conn: Connection,
    hold_id: int,
    *,
    reason: str | None = None,
    note: str | None = None,
    exposure_cents: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Reword an active hold; ``None`` keeps a field, empty note clears it."""
    require_credithold_schema(conn)
    cleaned_id = _clean_id(hold_id)
    cleaned_actor = clean_actor(actor)
    # The caller's fields are judged before any stored row, so a
    # bad reason, note, or exposure is a validation error even when
    # the hold is missing, released, or corrupt.
    cleaned = {
        "reason": _clean_reason(reason) if reason is not None else None,
        "note": _clean_note(note) if note is not None else None,
        "exposure_cents": _clean_exposure(exposure_cents) if exposure_cents is not None else None,
    }
    fields = ("reason", "note", "exposure_cents")
    return holds_operations.update_fields(
        _SPEC, conn, cleaned_id, cleaned_actor=cleaned_actor, cleaned=cleaned, fields=fields
    )


def release_hold(
    conn: Connection,
    hold_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Release an active hold, keeping its history.

    Re-releasing is a no-op. Releasing an orphan hold -- one whose
    customer the register does not hold -- stays open as the
    repair path, so only the hold being released is judged here.
    """
    return holds_operations.release_hold(_SPEC, conn, hold_id, note=note, actor=actor)


def check_credit_hold(conn: Connection, customer_code: str) -> dict[str, Any]:
    """Is the customer on credit hold right now, and under which hold?"""
    require_credithold_schema(conn)
    cleaned = require_code(customer_code, field="customer code")
    holds_operations.require_register(_SPEC, conn, cleaned, for_write=False)
    active = holds_operations.active_hold(_SPEC, conn, cleaned)
    return {"customer_code": cleaned, "on_hold": active is not None, "hold": active}
