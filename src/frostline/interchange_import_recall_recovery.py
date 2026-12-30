"""Recall recovery-ledger handler for snapshot import (version 6).

Recoveries are append-only history keyed operationally by exposure,
kind, quantity, reference, reason, recorder, and time; identical
rows are consumed one for one so a re-import converges instead of
doubling the ledger. A returned recovery names a real RMA of the
same customer, destroyed and written-off units carry a reason, and
after the section lands the ledger sums must match the exposure
counters they account for.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _consume_sibling,
    _field_upsert,
    _int,
    _lookup,
    _parent_row,
    _required_timestamp,
    _siblings,
    _text,
)
from frostline.interchange_import_recall import (
    check_recall_whole,
    exposure_key,
    guard_recall_child,
)
from frostline.recall import RECOVERY_KINDS
from frostline.recall_recovery import _verify_rma
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_recall_recoveries(imp: _Importer, rows: list[Any]) -> None:
    fields = ("kind", "qty_units", "reference", "reason", "recorded_by", "recorded_at")
    consumed: set[int] = set()
    touched: set[str] = set()
    touched_exposures: set[int] = set()

    def handle(row: dict[str, Any]) -> None:
        recall, customer_id, lot_id, reference = exposure_key(imp, row)
        number = str(recall["number"])
        touched.add(number)
        exposure = imp.conn.execute(
            "SELECT * FROM recall_exposures WHERE recall_id = ? "
            "AND customer_id = ? AND order_reference = ? AND lot_id = ?",
            (int(recall["id"]), customer_id, reference, lot_id),
        ).fetchone()
        if exposure is None:
            raise ValidationError(
                f"recall {number} has no exposure for order {reference} "
                "on that lot; recoveries account against an exposure"
            )
        touched_exposures.add(int(exposure["id"]))
        kind = require_choice(_text(row, "kind"), RECOVERY_KINDS, field="recovery kind")
        qty = require_positive_int(_int(row, "qty_units"), field="qty")
        recovery_reference = (
            require_code(_text(row, "reference"), field="reference")
            if _text(row, "reference").strip()
            else ""
        )
        reason = optional_text(_text(row, "reason"), field="reason")
        if kind == "returned" and not recovery_reference:
            raise ValidationError("returned units need the RMA number as reference")
        if kind in ("destroyed", "written_off") and not reason:
            raise ValidationError(f"{kind} units need a reason")
        values = (
            kind,
            qty,
            recovery_reference,
            reason,
            actor_name(_text(row, "recorded_by", default="operator")),
            _required_timestamp(row, "recorded_at"),
        )
        siblings = _siblings(imp.conn, "recall_recoveries", "exposure_id", int(exposure["id"]))
        existing_row = _consume_sibling(siblings, consumed, fields, values)
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is None and kind == "returned":
            # Identical rows already on record were verified when
            # they landed; re-verifying would count them twice
            # against the RMA's expected quantity.
            _verify_rma(imp.conn, recovery_reference, customer_id, qty)
        guard_recall_child(imp, recall, existing_row=existing_row, fields=fields, values=values)
        _field_upsert(
            imp,
            "recall_recoveries",
            f"{number}/{reference}/{kind}/{values[5]}",
            existing,
            table="recall_recoveries",
            fields=fields,
            values=values,
            insert_prefix=("recall_id", "exposure_id"),
            insert_values=(int(recall["id"]), int(exposure["id"]), *values),
        )

    imp._each("recall_recoveries", rows, handle)
    for exposure_id in sorted(touched_exposures):
        exposure = _parent_row(imp.conn, "recall_exposures", "id", exposure_id, "recall exposure")
        for kind, counter in (
            ("returned", "returned_units"),
            ("destroyed", "destroyed_units"),
            ("written_off", "written_off_units"),
        ):
            ledger = _lookup(
                imp.conn,
                "SELECT COALESCE(SUM(qty_units), 0) FROM recall_recoveries "
                "WHERE exposure_id = ? AND kind = ?",
                (exposure_id, kind),
            )
            if ledger != int(exposure[counter]):
                recall = _parent_row(
                    imp.conn, "recalls", "id", int(exposure["recall_id"]), "recall"
                )
                imp.errors.append(
                    {
                        "entity": "recall_recoveries",
                        "key": str(recall["number"]),
                        "error": (
                            f"recall {recall['number']} exposure "
                            f"{exposure['order_reference']} {kind} ledger "
                            f"sums to {ledger} but the counter reads "
                            f"{exposure[counter]}"
                        ),
                    }
                )
    for number in sorted(touched):
        check_recall_whole(imp, number)
