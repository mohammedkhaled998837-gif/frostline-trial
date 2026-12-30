"""EDI acknowledgement handler and coherence checks (version 8).

Split out of :mod:`frostline.interchange_import_edi` at the
acknowledgement seam so neither module breaches the size cap.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _field_upsert,
    _int,
    _opt_timestamp,
    _text,
)
from frostline.interchange_import_edi import _interchange, _sender_control
from frostline.validation import require_non_negative_int

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_edi_acknowledgements(imp: _Importer, rows: list[Any]) -> None:
    fields = ("order_reference", "interchange_id", "receiver_id", "segment_count")

    def handle(row: dict[str, Any]) -> None:
        control = _text(row, "control_number").strip()
        if not control:
            raise ValidationError("acknowledgement needs a control_number")
        sender = _text(row, "sender_id").strip()
        interchange_control = _text(row, "interchange_control_number").strip()
        if bool(sender) != bool(interchange_control):
            raise ValidationError(
                "acknowledgement sender and interchange control must be given together"
            )
        interchange_id: int | None = None
        if sender:
            interchange_id = int(_interchange(imp, sender, interchange_control)["id"])
        values = (
            _text(row, "order_reference").strip(),
            interchange_id,
            _text(row, "receiver_id").strip(),
            require_non_negative_int(_int(row, "segment_count"), field="segment count"),
        )
        if not values[0]:
            raise ValidationError(f"acknowledgement {control} names no order")
        existing_row = _existing_row(imp.conn, "edi_acknowledgements", "control_number", control)
        existing = int(existing_row["id"]) if existing_row is not None else None
        _field_upsert(
            imp,
            "edi_acknowledgements",
            control,
            existing,
            table="edi_acknowledgements",
            fields=fields,
            values=values,
            insert_prefix=("control_number",),
            insert_suffix=("generated_at",),
            insert_values=(control, *values, _required_generated(row)),
            before_update=lambda: _guard_ack(existing_row, control, fields, values),
        )

    imp._each("edi_acknowledgements", rows, handle)


def _required_generated(row: dict[str, Any]) -> str:
    generated = _opt_timestamp(row, "generated_at")
    if not generated:
        raise ValidationError("acknowledgement generated_at must be a timestamp")
    return generated


def _guard_ack(
    existing_row: sqlite3.Row | None,
    control: str,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    if existing_row is not None and values != tuple(existing_row[field] for field in fields):
        raise StateError(f"acknowledgement {control} is history; snapshot import cannot rewrite it")


def validate_edi_coherence(
    imp: _Importer,
    interchanges: list[Any],
    staged_orders: list[Any],
    segment_errors: list[Any],
) -> None:
    """Counts and statuses across the EDI sections must agree.

    Runs after the sections land, inside the import transaction, so
    a document whose interchange claims three transactions but
    carries two staged orders, or whose error counts disagree with
    its segment-error rows, is rejected whole.
    """
    for row in interchanges:
        if not isinstance(row, dict):
            continue
        try:
            sender, control = _sender_control(row)
            status = _text(row, "status", default="staged")
            declared_transactions = _int(row, "transaction_count")
            declared_errors = _int(row, "error_count")
        except ValidationError:
            continue  # the row handler already reported it
        staged = [
            item
            for item in staged_orders
            if isinstance(item, dict)
            and _text(item, "sender_id").strip() == sender
            and _text(item, "control_number").strip() == control
        ]
        errors = [
            item
            for item in segment_errors
            if isinstance(item, dict)
            and _text(item, "sender_id").strip() == sender
            and _text(item, "control_number").strip() == control
        ]
        label = f"interchange {sender}/{control}"
        if declared_transactions != len(staged):
            imp.errors.append(
                {
                    "entity": "edi_interchanges",
                    "key": f"{sender}/{control}",
                    "error": f"{label} declares {declared_transactions} "
                    f"transactions but carries {len(staged)} staged orders",
                }
            )
        if declared_errors != len(errors):
            imp.errors.append(
                {
                    "entity": "edi_interchanges",
                    "key": f"{sender}/{control}",
                    "error": f"{label} declares {declared_errors} errors "
                    f"but carries {len(errors)} segment errors",
                }
            )
        applied = sum(1 for item in staged if _text(item, "status") == "applied")
        expected = (
            "applied" if staged and applied == len(staged) else "partial" if applied else status
        )
        if status in ("applied", "partial", "staged") and status != expected:
            imp.errors.append(
                {
                    "entity": "edi_interchanges",
                    "key": f"{sender}/{control}",
                    "error": f"{label} is {status} but {applied} of "
                    f"{len(staged)} staged orders applied",
                }
            )
        if status == "rejected" and applied:
            imp.errors.append(
                {
                    "entity": "edi_interchanges",
                    "key": f"{sender}/{control}",
                    "error": f"{label} is rejected but carries applied orders",
                }
            )
        for item in staged:
            index = item.get("staged_order_index")
            declared = item.get("error_count")
            carried = sum(1 for error in errors if error.get("staged_order_index") == index)
            if isinstance(declared, int) and declared != carried:
                imp.errors.append(
                    {
                        "entity": "edi_staged_orders",
                        "key": f"{sender}/{control}#{index}",
                        "error": f"staged order {sender}/{control}#{index} "
                        f"declares {declared} errors but carries {carried}",
                    }
                )
