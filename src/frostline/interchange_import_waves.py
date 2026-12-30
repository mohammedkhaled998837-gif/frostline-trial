"""Picking wave handlers for snapshot import (format version 6).

Waves are keyed by number, members by wave plus order reference.
Orders are not snapshot entities, so a member links only when its
order already exists. A completed or cancelled wave is terminal:
an identical re-import converges, any rewrite is refused, and new
or changed members cannot be added under a pre-existing finished
wave (restoring finished history into a fresh database still
works, because the wave arrives in the same document).

Validation mirrors the wave service: status and stamps agree, a
named chamber must exist, member failure and removal stamps match
the member status, and an order sits in at most one open wave.
After members land, wave/member coherence is checked as a whole:
a completed wave's members are done or removed with at least one
done, a cancelled wave's members are all removed, and a planned
wave holds only pending or removed members.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_row,
    _field_upsert,
    _guard_child,
    _lookup,
    _opt_timestamp,
    _optional_code,
    _parent_row,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
)
from frostline.validation import optional_text, require_choice, require_code
from frostline.waves_common import MEMBER_STATUSES, WAVE_STATUSES

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL = ("completed", "cancelled")
_OPEN_MEMBER = ("pending", "reserved", "failed", "picking")


def import_picking_waves(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "status",
        "zone",
        "chamber_code",
        "note",
        "labour_task_number",
        "released_at",
        "completed_at",
        "cancelled_at",
        "cancel_reason",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="wave number")
        status = require_choice(
            _text(row, "status", default="planned"), WAVE_STATUSES, field="status"
        )
        chamber_code = _optional_code(row, "chamber_code")
        if chamber_code and (
            _lookup(
                imp.conn,
                "SELECT id FROM chambers WHERE UPPER(code) = ?",
                (chamber_code,),
            )
            is None
        ):
            raise NotFoundError("chamber", chamber_code)
        stamps = {
            "released_at": _opt_timestamp(row, "released_at"),
            "completed_at": _opt_timestamp(row, "completed_at"),
            "cancelled_at": _opt_timestamp(row, "cancelled_at"),
        }
        _check_stamps(
            f"wave {number}",
            status,
            stamps,
            {
                "completed_at": ("completed",),
                "cancelled_at": ("cancelled",),
            },
        )
        if status in ("released", "picking", "completed") and not stamps["released_at"]:
            raise ValidationError(f"wave {number} is {status} but has no released_at")
        if status == "planned" and stamps["released_at"]:
            raise ValidationError(f"wave {number} is planned but carries a released_at")
        values = (
            status,
            optional_text(_text(row, "zone"), field="zone", max_length=60),
            chamber_code,
            optional_text(_text(row, "note"), field="note"),
            _optional_code(row, "labour_task_number"),
            stamps["released_at"],
            stamps["completed_at"],
            stamps["cancelled_at"],
            optional_text(_text(row, "cancel_reason"), field="cancel reason"),
        )
        existing_row = _existing_row(imp.conn, "picking_waves", "number", number)
        _terminal_field_upsert(
            imp,
            "picking_waves",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"wave {number}",
            terminal_statuses=_TERMINAL,
            key_field="number",
            insert_split=5,
        )

    imp._each("picking_waves", rows, handle)


def import_wave_orders(imp: _Importer, rows: list[Any]) -> None:
    fields = ("status", "failure_reason", "added_at", "reserved_at", "removed_at", "remove_reason")

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "wave_number"), field="wave_number")
        wave = _parent_row(imp.conn, "picking_waves", "number", number, "picking wave")
        reference = require_code(_text(row, "order_reference"), field="order_reference")
        order = imp.conn.execute(
            "SELECT * FROM orders WHERE UPPER(reference) = ?", (reference,)
        ).fetchone()
        if order is None:
            raise NotFoundError("order", reference)
        status = require_choice(
            _text(row, "status", default="pending"), MEMBER_STATUSES, field="status"
        )
        failure_reason = optional_text(_text(row, "failure_reason"), field="failure reason")
        if status == "failed" and not failure_reason:
            raise ValidationError(
                f"wave {number} member {reference} failed but carries no failure_reason"
            )
        if status != "failed" and failure_reason:
            raise ValidationError(
                f"wave {number} member {reference} is {status} but carries a failure_reason"
            )
        stamps = {
            "reserved_at": _opt_timestamp(row, "reserved_at"),
            "removed_at": _opt_timestamp(row, "removed_at"),
        }
        _check_stamps(
            f"wave {number} member {reference}",
            status,
            stamps,
            {"removed_at": ("removed",)},
        )
        if status in ("reserved", "picking") and not stamps["reserved_at"]:
            raise ValidationError(
                f"wave {number} member {reference} is {status} but has no reserved_at"
            )
        if status == "pending" and stamps["reserved_at"]:
            raise ValidationError(
                f"wave {number} member {reference} is pending but carries a reserved_at"
            )
        values = (
            status,
            failure_reason,
            _required_timestamp(row, "added_at"),
            stamps["reserved_at"],
            stamps["removed_at"],
            optional_text(_text(row, "remove_reason"), field="remove reason"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM wave_orders WHERE wave_id = ? AND order_id = ?",
            (int(wave["id"]), int(order["id"])),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        if status in _OPEN_MEMBER:
            holder = imp.conn.execute(
                "SELECT w.number AS number FROM wave_orders wo "
                "JOIN picking_waves w ON w.id = wo.wave_id "
                "WHERE wo.order_id = ? AND wo.wave_id <> ? "
                "AND wo.status IN ('pending', 'reserved', 'failed', 'picking') "
                "LIMIT 1",
                (int(order["id"]), int(wave["id"])),
            ).fetchone()
            if holder is not None:
                raise ConflictError(
                    f"order {reference} is already in open wave "
                    f"{holder['number']}; an order sits in one open wave"
                )
        _guard_child(
            imp,
            parent_entity="picking_waves",
            parent_key=number,
            parent_status=str(wave["status"]),
            terminal_statuses=_TERMINAL,
            label=f"wave {number} is {wave['status']}",
            existing_row=existing_row,
            fields=fields,
            incoming=values,
        )
        _field_upsert(
            imp,
            "wave_orders",
            f"{number}/{reference}",
            existing,
            table="wave_orders",
            fields=fields,
            values=values,
            insert_prefix=("wave_id", "order_id"),
            insert_values=(int(wave["id"]), int(order["id"]), *values),
        )

    imp._each("wave_orders", rows, handle)


# Wave coherence lives in ``waves_import_coherence`` (split for
# size); re-exported here so snapshot import sees one picking-wave
# handler module.
from frostline.waves_import_coherence import (  # noqa: E402
    validate_wave_coherence as validate_wave_coherence,  # noqa: PLC0414
)
