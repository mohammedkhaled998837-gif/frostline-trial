"""Pallet movement handler for snapshot import (format version 4).

The pallet type handler lives in
:mod:`frostline.interchange_import_pallet_types` and is re-exported
below. Types are keyed by code; movements, which have no code, are keyed
operationally by type, kind, occurrence, customer, reference, and
quantity. A retired type is terminal and takes no new movements this
import did not itself create. The movement ledger is append-only, so
an existing movement only ever converges identically: corrections
are compensating movements, never edits, exactly as the pallet
service records them. Per-row stock and balance guards are not
replayed during import -- the service judges those against ledger
totals at record time and backdated movements are legitimate history
-- but the final ledger for every touched type must still satisfy
the invariants the service maintains: stock and the repair pool
never end negative.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import DatabaseError, NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _optional_code,
    _text,
    _timestamp,
)
from frostline.pallets import _validate_movement_shape
from frostline.pallets_common import (
    MOVEMENT_KINDS,
    REFERENCE_KINDS,
    repair_pool,
    stock,
)
from frostline.timeutil import require_not_future
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _guard_new_movement(
    imp: _Importer,
    *,
    pallet_type: Any,
    type_code: str,
    customer: Any,
    customer_code: str,
    kind: str,
) -> None:
    """Retired types and closed customers take no new movements."""
    if str(pallet_type["status"]) == "retired" and not imp.was_created("pallet_types", type_code):
        raise StateError(f"pallet type {type_code} is retired; movements cannot be added to it")
    if customer is None or imp.was_created("customers", customer_code):
        return
    if str(customer["status"]) == "closed":
        raise StateError(
            f"customer {customer_code} is closed; pallet movements are refused for closed customers"
        )
    if str(customer["status"]) == "suspended" and kind == "shipped_out":
        raise StateError(
            f"customer {customer_code} is suspended; pallets "
            "cannot ship out, though returns are still accepted"
        )


def import_pallet_movements(imp: _Importer, rows: list[Any]) -> None:
    touched: dict[str, int] = {}
    # Identical movements are legitimate ledger history (two equal
    # shipments on one reference), so matching rows are consumed
    # one-for-one instead of collapsing onto the first match.
    consumed: dict[tuple[Any, ...], int] = {}

    def handle(row: dict[str, Any]) -> None:
        type_code = require_code(_text(row, "pallet_type_code"), field="pallet_type_code")
        pallet_type = imp.conn.execute(
            "SELECT * FROM pallet_types WHERE code = ?", (type_code,)
        ).fetchone()
        if pallet_type is None:
            raise NotFoundError("pallet type", type_code)
        kind = require_choice(_text(row, "kind"), MOVEMENT_KINDS, field="kind")
        qty = require_positive_int(_int(row, "qty"), field="qty")
        customer_code = _optional_code(row, "customer_code")
        reference_kind = _text(row, "reference_kind")
        reference_code = _optional_code(row, "reference_code")
        if bool(reference_kind.strip()) != bool(reference_code):
            raise ValidationError("reference_kind and reference_code must be given together")
        if reference_kind.strip():
            reference_kind = require_choice(reference_kind, REFERENCE_KINDS, field="reference_kind")
        else:
            reference_kind = ""
        reason = optional_text(_text(row, "reason"), field="reason")
        _validate_movement_shape(
            kind=kind,
            exchangeable=bool(pallet_type["exchangeable"]),
            customer_code=customer_code or None,
            reason=reason,
        )
        customer_id: int | None = None
        customer = None
        if customer_code:
            customer = imp.conn.execute(
                "SELECT * FROM customers WHERE code = ?", (customer_code,)
            ).fetchone()
            if customer is None:
                raise NotFoundError("customer", customer_code)
            customer_id = int(customer["id"])
        occurred_at = require_not_future(_text(row, "occurred_at"), field="occurred_at")
        values = (
            reason,
            optional_text(_text(row, "note"), field="note"),
            actor_name(_text(row, "actor", default="operator")),
        )
        type_id = int(pallet_type["id"])
        touched[type_code] = type_id
        key = (type_id, kind, qty, occurred_at, customer_id, reference_kind, reference_code)
        candidates = imp.conn.execute(
            "SELECT * FROM pallet_movements WHERE pallet_type_id = ? "
            "AND kind = ? AND qty = ? AND occurred_at = ? "
            "AND customer_id IS ? AND reference_kind = ? "
            "AND reference_code = ? ORDER BY id",
            key,
        ).fetchall()
        index = consumed.get(key, 0)
        consumed[key] = index + 1
        existing_row = candidates[index] if index < len(candidates) else None
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None:
            _guard_new_movement(
                imp,
                pallet_type=pallet_type,
                type_code=type_code,
                customer=customer,
                customer_code=customer_code,
                kind=kind,
            )

        def before_update() -> None:
            if existing_row is None:  # upsert only updates existing rows
                raise DatabaseError("pallet movement update lost its existing row")
            current = (
                str(existing_row["reason"]),
                str(existing_row["note"]),
                str(existing_row["actor"]),
            )
            if values != current:
                raise StateError(
                    f"pallet movement {type_code}/{kind}@{occurred_at}: the "
                    "movement ledger is append-only; corrections are "
                    "compensating movements, never edits"
                )

        imp.upsert(
            "pallet_movements",
            f"{type_code}/{kind}@{occurred_at}/{customer_code}/"
            f"{reference_kind}:{reference_code}x{qty}",
            existing,
            insert_sql=(
                "INSERT INTO pallet_movements (pallet_type_id, kind, qty, "
                "customer_id, reference_kind, reference_code, reason, "
                "note, actor, occurred_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                type_id,
                kind,
                qty,
                customer_id,
                reference_kind,
                reference_code,
                *values,
                occurred_at,
                _timestamp(row, "created_at"),
            ),
            update_sql=("UPDATE pallet_movements SET reason = ?, note = ?, actor = ? WHERE id = ?"),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("pallet_movements", rows, handle)
    _check_ledger_invariants(imp, touched)


def _check_ledger_invariants(imp: _Importer, touched: dict[str, int]) -> None:
    """Final stock and repair pool never end negative for touched types."""
    for type_code, type_id in sorted(touched.items()):
        on_hand = stock(imp.conn, type_id)
        if on_hand < 0:
            imp.errors.append(
                {
                    "entity": "pallet_movements",
                    "key": type_code,
                    "error": (
                        f"pallet type {type_code} ledger ends with negative "
                        f"stock ({on_hand}); the movements cannot all be real"
                    ),
                }
            )
        pool = repair_pool(imp.conn, type_id)
        if pool < 0:
            imp.errors.append(
                {
                    "entity": "pallet_movements",
                    "key": type_code,
                    "error": (
                        f"pallet type {type_code} ledger repairs more "
                        f"pallets than were damaged (pool {pool})"
                    ),
                }
            )


# Pallet types live in ``interchange_import_pallet_types`` (split for
# size); re-exported here so existing imports keep working.
from frostline.interchange_import_pallet_types import import_pallet_types  # noqa: E402,F401
