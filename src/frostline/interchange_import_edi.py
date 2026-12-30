"""EDI handlers for snapshot import (format version 8).

Interchanges are keyed by sender and control number, staged
orders by interchange and their position inside it (a reference
can repeat in one file; the duplicate is itself staged as an
error), lines and segment errors under their staged order, and
acknowledgements by outbound control number.

An applied or rejected interchange is terminal: an identical
re-import converges, any rewrite is refused, and children cannot
be added or changed under a pre-existing terminal interchange or
applied staged order (restoring finished history into a fresh
database still works, because the parents arrive in the same
document). Lines and segment errors are append-only history:
identical rows are consumed one-for-one, and a changed row under
a pre-existing staged order is refused rather than silently
duplicated.

Validation mirrors the EDI service: status and stamps agree,
error counts match the segment-error rows, transaction counts
match the staged orders, and interchange status matches how many
of its orders applied. Orders themselves are not snapshot
entities, so an applied staged order's created reference and an
acknowledgement's order reference ride as data.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.edi_reports import INTERCHANGE_STATUSES
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _field_upsert,
    _guard_child,
    _int,
    _opt_timestamp,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.validation import optional_text, require_choice, require_non_negative_int

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_STAGED_STATUSES = ("staged", "error", "applied")
_TERMINAL = ("applied", "rejected")


def _sender_control(row: dict[str, Any]) -> tuple[str, str]:
    sender = _text(row, "sender_id").strip()
    control = _text(row, "control_number").strip()
    if not sender or not control:
        raise ValidationError("EDI rows need a sender_id and control_number")
    return sender, control


def _interchange(imp: _Importer, sender: str, control: str) -> sqlite3.Row:
    row = imp.conn.execute(
        "SELECT * FROM edi_interchanges WHERE sender_id = ? AND control_number = ?",
        (sender, control),
    ).fetchone()
    if row is None:
        raise NotFoundError("edi interchange", f"{sender}/{control}")
    found: sqlite3.Row = row
    return found


def _staged_at(imp: _Importer, interchange_id: int, index: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = imp.conn.execute(
        "SELECT * FROM edi_staged_orders WHERE interchange_id = ? ORDER BY id LIMIT 1 OFFSET ?",
        (interchange_id, index),
    ).fetchone()
    return row


def _index(row: dict[str, Any]) -> int:
    return require_non_negative_int(_int(row, "staged_order_index"), field="staged order index")


def import_edi_interchanges(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "receiver_id",
        "interchange_at",
        "source_name",
        "status",
        "transaction_count",
        "segment_count",
        "error_count",
        "applied_at",
    )

    def handle(row: dict[str, Any]) -> None:
        sender, control = _sender_control(row)
        status = require_choice(
            _text(row, "status", default="staged"), INTERCHANGE_STATUSES, field="status"
        )
        applied_at = _opt_timestamp(row, "applied_at")
        if status in ("applied", "partial") and not applied_at:
            raise ValidationError(f"interchange {sender}/{control} is {status} with no applied_at")
        if status in ("staged", "rejected") and applied_at:
            raise ValidationError(f"interchange {sender}/{control} is {status} but was applied")
        values = (
            _text(row, "receiver_id").strip(),
            _opt_timestamp(row, "interchange_at"),
            optional_text(_text(row, "source_name"), field="source name", max_length=200),
            status,
            require_non_negative_int(_int(row, "transaction_count"), field="transaction count"),
            require_non_negative_int(_int(row, "segment_count"), field="segment count"),
            require_non_negative_int(_int(row, "error_count"), field="error count"),
            applied_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM edi_interchanges WHERE sender_id = ? AND control_number = ?",
            (sender, control),
        ).fetchone()
        _terminal_field_upsert(
            imp,
            "edi_interchanges",
            f"{sender}/{control}",
            existing_row,
            table="edi_interchanges",
            fields=fields,
            values=values,
            insert_prefix=("sender_id", "control_number"),
            insert_suffix=("received_at",),
            insert_values=(sender, control, *values, _timestamp(row, "received_at")),
            label=f"interchange {sender}/{control}",
            terminal_statuses=_TERMINAL,
        )

    imp._each("edi_interchanges", rows, handle)


def import_edi_staged_orders(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "transaction_control",
        "order_reference",
        "customer_code",
        "requested_ship_at",
        "carrier",
        "note",
        "status",
        "error_count",
        "created_order_reference",
        "applied_at",
    )

    def handle(row: dict[str, Any]) -> None:
        sender, control = _sender_control(row)
        interchange = _interchange(imp, sender, control)
        index = _index(row)
        key = f"{sender}/{control}#{index}"
        status = require_choice(
            _text(row, "status", default="staged"), _STAGED_STATUSES, field="status"
        )
        error_count = require_non_negative_int(_int(row, "error_count"), field="error count")
        created_reference = _text(row, "created_order_reference").strip()
        applied_at = _opt_timestamp(row, "applied_at")
        if status == "applied" and (not created_reference or not applied_at):
            raise ValidationError(f"staged order {key} is applied but names no created order")
        if status != "applied" and (created_reference or applied_at):
            raise ValidationError(f"staged order {key} is {status} but carries an application")
        if status == "error" and error_count == 0:
            raise ValidationError(f"staged order {key} is error with no errors")
        if status == "staged" and error_count:
            raise ValidationError(f"staged order {key} is staged but carries errors")
        values = (
            _text(row, "transaction_control").strip(),
            _text(row, "order_reference").strip(),
            _text(row, "customer_code").strip(),
            _opt_timestamp(row, "requested_ship_at"),
            optional_text(_text(row, "carrier"), field="carrier", max_length=100),
            optional_text(_text(row, "note"), field="note", max_length=1000),
            status,
            error_count,
            created_reference,
            applied_at,
        )
        existing_row = _staged_at(imp, int(interchange["id"]), index)
        if existing_row is not None and (
            str(existing_row["transaction_control"]) != values[0]
            or str(existing_row["order_reference"]) != values[1]
        ):
            raise ValidationError(
                f"staged order {key} position is held by "
                f"{existing_row['order_reference']!r}; refusing to rewrite it"
            )
        _guard_child(
            imp,
            parent_entity="edi_interchanges",
            parent_key=f"{sender}/{control}",
            parent_status=str(interchange["status"]),
            terminal_statuses=_TERMINAL,
            label=f"interchange {sender}/{control} is {interchange['status']}",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _terminal_field_upsert(
            imp,
            "edi_staged_orders",
            key,
            existing_row,
            table="edi_staged_orders",
            fields=fields,
            values=values,
            insert_prefix=("interchange_id",),
            insert_suffix=("staged_at",),
            insert_values=(int(interchange["id"]), *values, _timestamp(row, "staged_at")),
            label=f"staged order {key}",
            terminal_statuses=("applied",),
        )

    imp._each("edi_staged_orders", rows, handle)


def _parent_staged(imp: _Importer, row: dict[str, Any]) -> tuple[sqlite3.Row, sqlite3.Row, str]:
    sender, control = _sender_control(row)
    interchange = _interchange(imp, sender, control)
    index = _index(row)
    staged = _staged_at(imp, int(interchange["id"]), index)
    if staged is None:
        raise NotFoundError("staged order", f"{sender}/{control}#{index}")
    return interchange, staged, f"{sender}/{control}#{index}"


def _guard_history(
    imp: _Importer,
    interchange: sqlite3.Row,
    staged: sqlite3.Row,
    key: str,
    label: str,
) -> None:
    """Refuse new history rows under finished parents."""
    sender, control = str(interchange["sender_id"]), str(interchange["control_number"])
    if str(interchange["status"]) in _TERMINAL and not imp.was_created(
        "edi_interchanges", f"{sender}/{control}"
    ):
        raise StateError(f"{label}; interchange {sender}/{control} is {interchange['status']}")
    if str(staged["status"]) == "applied" and not imp.was_created("edi_staged_orders", key):
        raise StateError(f"{label}; staged order {key} is applied")


def import_edi_staged_lines(imp: _Importer, rows: list[Any]) -> None:
    matched: dict[int, set[int]] = {}

    def handle(row: dict[str, Any]) -> None:
        interchange, staged, key = _parent_staged(imp, row)
        if _text(row, "order_reference").strip() != str(staged["order_reference"]):
            raise ValidationError(f"staged line names a different order than {key}")
        values = (
            require_non_negative_int(_int(row, "line_number"), field="line number"),
            _text(row, "sku").strip(),
            require_non_negative_int(_int(row, "qty_units"), field="qty units"),
            _text(row, "uom").strip(),
        )
        seen = matched.setdefault(int(staged["id"]), set())
        existing_row = next(
            (
                candidate
                for candidate in imp.conn.execute(
                    "SELECT * FROM edi_staged_lines WHERE staged_order_id = ? ORDER BY id",
                    (int(staged["id"]),),
                )
                if int(candidate["id"]) not in seen
                and tuple(candidate[field] for field in ("line_number", "sku", "qty_units", "uom"))
                == values
            ),
            None,
        )
        if existing_row is None:
            _guard_history(imp, interchange, staged, key, f"staged line for {key}")
            if (
                not imp.was_created("edi_staged_orders", key)
                and imp.conn.execute(
                    "SELECT 1 FROM edi_staged_lines WHERE staged_order_id = ?",
                    (int(staged["id"]),),
                ).fetchone()
            ):
                raise StateError(
                    f"staged lines for {key} are history; snapshot import "
                    "cannot add or rewrite them"
                )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is not None:
            seen.add(existing)
        _field_upsert(
            imp,
            "edi_staged_lines",
            f"{key}@{values[0]}",
            existing,
            table="edi_staged_lines",
            fields=("line_number", "sku", "qty_units", "uom"),
            values=values,
            insert_prefix=("staged_order_id",),
            insert_values=(int(staged["id"]), *values),
        )

    imp._each("edi_staged_lines", rows, handle)


def import_edi_segment_errors(imp: _Importer, rows: list[Any]) -> None:
    matched: dict[int, set[int]] = {}

    def handle(row: dict[str, Any]) -> None:
        sender, control = _sender_control(row)
        interchange = _interchange(imp, sender, control)
        index = _int(row, "staged_order_index", default=-1)
        staged: sqlite3.Row | None = None
        key = f"{sender}/{control}"
        if index >= 0:
            staged = _staged_at(imp, int(interchange["id"]), index)
            if staged is None:
                raise NotFoundError("staged order", f"{key}#{index}")
            key = f"{key}#{index}"
        elif index != -1:
            raise ValidationError(f"staged order index must be -1 or more, got {index}")
        segment_text = _text(row, "segment_text")
        message = _text(row, "message")
        if not message.strip():
            raise ValidationError("segment error message must not be empty")
        if len(segment_text) > 500 or len(message) > 1000:
            raise ValidationError("segment error text is implausibly long")
        values = (
            require_non_negative_int(_int(row, "segment_index"), field="segment index"),
            _text(row, "segment_tag").strip(),
            segment_text,
            message,
        )
        staged_id = int(staged["id"]) if staged is not None else None
        seen = matched.setdefault(int(interchange["id"]), set())
        existing_row = next(
            (
                candidate
                for candidate in imp.conn.execute(
                    "SELECT * FROM edi_segment_errors WHERE interchange_id = ? ORDER BY id",
                    (int(interchange["id"]),),
                )
                if int(candidate["id"]) not in seen
                and (
                    int(candidate["staged_order_id"])
                    if candidate["staged_order_id"] is not None
                    else None
                )
                == staged_id
                and tuple(
                    candidate[field]
                    for field in ("segment_index", "segment_tag", "segment_text", "message")
                )
                == values
            ),
            None,
        )
        if existing_row is None:
            if staged is not None:
                _guard_history(imp, interchange, staged, key, f"segment error for {key}")
            elif str(interchange["status"]) in _TERMINAL and not imp.was_created(
                "edi_interchanges", f"{sender}/{control}"
            ):
                raise StateError(f"segment error for {key}; interchange is {interchange['status']}")
            if (
                not imp.was_created("edi_interchanges", f"{sender}/{control}")
                and (staged is None or not imp.was_created("edi_staged_orders", key))
                and imp.conn.execute(
                    "SELECT 1 FROM edi_segment_errors WHERE interchange_id = ?",
                    (int(interchange["id"]),),
                ).fetchone()
            ):
                raise StateError(
                    f"segment errors for {sender}/{control} are history; "
                    "snapshot import cannot add or rewrite them"
                )
        existing = int(existing_row["id"]) if existing_row is not None else None
        if existing is not None:
            seen.add(existing)
        _field_upsert(
            imp,
            "edi_segment_errors",
            f"{key}@{values[0]}",
            existing,
            table="edi_segment_errors",
            fields=("segment_index", "segment_tag", "segment_text", "message"),
            values=values,
            insert_prefix=("interchange_id", "staged_order_id"),
            insert_suffix=("created_at",),
            insert_values=(
                int(interchange["id"]),
                staged_id,
                *values,
                _timestamp(row, "created_at"),
            ),
        )

    imp._each("edi_segment_errors", rows, handle)
