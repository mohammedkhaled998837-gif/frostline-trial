"""Pallet movement recording: the ledger write path and its guards.

Split from :mod:`frostline.pallets` for size; ``record_movement``
and its shape/customer guards are re-exported there so callers see
one pallets module. The balance model is documented in
:mod:`frostline.pallets`. Issuing (``shipped_out``) consults the
pallet-hold fence inside the transaction; returns, write-offs,
and repairs stay open so pallets already out can still be
accounted for while a pool is fenced.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.catalog import require_customer
from frostline.errors import InsufficientStockError, StateError, ValidationError
from frostline.pallethold import refuse_if_pallet_held
from frostline.pallets_common import (
    MOVEMENT_KINDS,
    REFERENCE_KINDS,
    WRITE_OFF_KINDS,
    audit_pallet_movement,
    balance,
    movement_record,
    repair_pool,
    require_type,
    stock,
)
from frostline.pallets_schema import require_pallets_schema
from frostline.timeutil import now_ts, require_not_future
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
)


def _validate_movement_shape(
    *,
    kind: str,
    exchangeable: bool,
    customer_code: str | None,
    reason: str,
) -> None:
    """Which kinds may name a customer, per the balance model."""
    if kind in WRITE_OFF_KINDS and not reason:
        raise ValidationError(f"a {kind} write-off needs a reason")
    if not exchangeable:
        if kind == "returned":
            raise ValidationError(
                "returned does not apply to a non-exchangeable pallet type; "
                "pallets that come back are received_in stock"
            )
        if customer_code is not None:
            raise ValidationError(
                "a non-exchangeable pallet type never names a customer; "
                "no exchange balance accrues on one-way pallets"
            )
        return
    if kind in ("shipped_out", "returned") and customer_code is None:
        raise ValidationError(f"a {kind} movement must name the customer")
    if kind == "repaired" and customer_code is not None:
        raise ValidationError(
            "repaired pallets come back into warehouse stock and never "
            "name a customer; a customer returning damaged pallets is "
            "a returned movement followed by a warehouse damaged write-off"
        )


def _require_open_customer(
    conn: sqlite3.Connection, customer_code: str, *, kind: str
) -> sqlite3.Row:
    customer = require_customer(conn, customer_code)
    if customer["status"] == "closed":
        raise StateError(
            f"customer {customer['code']} is closed; "
            "pallet movements are refused for closed customers"
        )
    if customer["status"] == "suspended" and kind == "shipped_out":
        raise StateError(
            f"customer {customer['code']} is suspended; "
            "pallets cannot ship out, though returns are still accepted"
        )
    return customer


def record_movement(
    conn: sqlite3.Connection,
    type_code: str,
    *,
    kind: str,
    qty: int,
    customer_code: str | None = None,
    reference_kind: str = "",
    reference_code: str = "",
    reason: str = "",
    note: str = "",
    occurred_at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Append one pallet movement and return it with resulting totals.

    All state checks (type active, customer open, stock and balance
    guards) are judged inside the write transaction from the ledger
    as it stands, so two dock doors recording at once cannot both
    ship the same last pallets.
    """
    require_pallets_schema(conn)
    clean_kind = require_choice(kind, MOVEMENT_KINDS, field="movement kind")
    clean_qty = require_positive_int(qty, field="quantity")
    clean_reason = optional_text(reason, field="reason")
    clean_note = optional_text(note, field="note")
    if bool(reference_kind.strip()) != bool(reference_code.strip()):
        raise ValidationError("reference kind and reference code must be given together")
    clean_reference_kind = (
        require_choice(reference_kind, REFERENCE_KINDS, field="reference kind")
        if reference_kind.strip()
        else ""
    )
    clean_reference_code = (
        require_code(reference_code, field="reference code") if reference_code.strip() else ""
    )
    occurred = require_not_future(occurred_at, field="occurred at") if occurred_at else now_ts()
    with db_module.transaction(conn):
        pallet_type = require_type(conn, type_code)
        type_id = int(pallet_type["id"])
        if pallet_type["status"] == "retired":
            raise StateError(
                f"pallet type {pallet_type['code']} is retired; "
                "no new movements are accepted for it"
            )
        if clean_kind == "shipped_out":
            refuse_if_pallet_held(conn, str(pallet_type["code"]))
        _validate_movement_shape(
            kind=clean_kind,
            exchangeable=bool(pallet_type["exchangeable"]),
            customer_code=customer_code,
            reason=clean_reason,
        )
        customer = (
            _require_open_customer(conn, customer_code, kind=clean_kind)
            if customer_code is not None
            else None
        )
        if clean_kind == "shipped_out" or (clean_kind in WRITE_OFF_KINDS and customer is None):
            on_hand = stock(conn, type_id)
            if clean_qty > on_hand:
                raise InsufficientStockError(
                    f"pallet type {pallet_type['code']}", clean_qty, on_hand
                )
        if clean_kind in WRITE_OFF_KINDS and customer is not None:
            owed = balance(conn, type_id, int(customer["id"]))
            if clean_qty > owed:
                raise StateError(
                    f"cannot write off {clean_qty} {pallet_type['code']} pallets "
                    f"for customer {customer['code']}: they owe {owed}; "
                    "a write-off cannot exceed the pallets in their hands"
                )
        if clean_kind == "repaired":
            pool = repair_pool(conn, type_id)
            if clean_qty > pool:
                raise StateError(
                    f"cannot repair {clean_qty} {pallet_type['code']} pallets: "
                    f"only {pool} damaged pallets are awaiting repair"
                )
        cursor = conn.execute(
            "INSERT INTO pallet_movements (pallet_type_id, kind, qty, customer_id, "
            "reference_kind, reference_code, reason, note, actor, occurred_at, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                type_id,
                clean_kind,
                clean_qty,
                int(customer["id"]) if customer is not None else None,
                clean_reference_kind,
                clean_reference_code,
                clean_reason,
                clean_note,
                actor_name(actor),
                occurred,
                now_ts(),
            ),
        )
        movement_id = int(cursor.lastrowid or 0)
        audit_pallet_movement(
            conn,
            actor,
            clean_kind,
            movement_id,
            {
                "pallet_type_code": str(pallet_type["code"]),
                "qty": clean_qty,
                "customer_code": str(customer["code"]) if customer is not None else "",
                "reference_kind": clean_reference_kind,
                "reference_code": clean_reference_code,
                "reason": clean_reason,
            },
        )
        row = conn.execute(
            "SELECT m.*, t.code AS pallet_type_code, c.code AS customer_code "
            "FROM pallet_movements m "
            "JOIN pallet_types t ON t.id = m.pallet_type_id "
            "LEFT JOIN customers c ON c.id = m.customer_id "
            "WHERE m.id = ?",
            (movement_id,),
        ).fetchone()
        record = movement_record(row)
        record["stock_on_hand"] = stock(conn, type_id)
        record["repair_pool"] = repair_pool(conn, type_id)
        if customer is not None:
            record["customer_balance"] = balance(conn, type_id, int(customer["id"]))
        return record
