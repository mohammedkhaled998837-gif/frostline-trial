"""Nonconformance and corrective-action handlers for snapshot import.

Split from ``interchange_import_quality`` (checklists, inspections,
results) to keep both halves readable. A nonconformance is keyed by
its number and points at its inspection, result, chamber, lot, and
excursion by code; corrective actions are keyed by NCR number,
title, owner, due date, and creation timestamp. Closed and void
nonconformances and closed or cancelled actions are terminal, and
new actions cannot be added under a finished nonconformance this
import did not itself create.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _int,
    _opt_timestamp,
    _optional_code,
    _resolve_optional,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.interchange_import_quality import (
    _excursion_ref,
    _inspection_ref,
    _lot_ref,
    _required_severity,
)
from frostline.validation import optional_text, require_choice, require_code, require_text

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_quality_nonconformances(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "source",
        "inspection_id",
        "result_id",
        "chamber_id",
        "lot_id",
        "excursion_id",
        "severity",
        "status",
        "title",
        "description",
        "raised_by",
        "raised_at",
        "containment_note",
        "closed_at",
        "closed_by",
        "closure_note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="number")
        inspection = _inspection_ref(imp, row)
        inspection_id = int(inspection["id"]) if inspection is not None else None
        result_position = _int(row, "result_item_position")
        result_id: int | None = None
        if result_position:
            if inspection is None:
                raise ValidationError(f"nonconformance {number} names a result but no inspection")
            found = imp.conn.execute(
                "SELECT r.id FROM quality_inspection_results r "
                "JOIN quality_checklist_items i ON i.id = r.item_id "
                "WHERE r.inspection_id = ? AND i.position = ?",
                (inspection_id, result_position),
            ).fetchone()
            if found is None:
                raise NotFoundError("quality inspection result", f"{number}#{result_position}")
            result_id = int(found["id"])
        chamber_code = _optional_code(row, "chamber_code")
        chamber_id = _resolve_optional(
            imp.conn,
            "SELECT id FROM chambers WHERE code = ?",
            (chamber_code,),
            "chamber",
            chamber_code,
        )
        status = require_choice(
            _text(row, "status", default="open"),
            ("open", "contained", "closed", "void"),
            field="status",
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM quality_nonconformances WHERE number = ?", (number,)
        ).fetchone()
        values = (
            require_choice(
                _text(row, "source", default="manual"),
                ("inspection", "manual", "excursion"),
                field="source",
            ),
            inspection_id,
            result_id,
            chamber_id,
            _lot_ref(imp, row),
            _excursion_ref(imp, row),
            _required_severity(
                row,
                "severity",
                str(existing_row["severity"]) if existing_row is not None else None,
            ),
            status,
            require_text(_text(row, "title"), field="title"),
            optional_text(_text(row, "description"), field="description"),
            optional_text(_text(row, "raised_by", default="operator"), field="raised_by")
            or "operator",
            _timestamp(row, "raised_at"),
            optional_text(_text(row, "containment_note"), field="containment_note"),
            _opt_timestamp(row, "closed_at"),
            optional_text(_text(row, "closed_by"), field="closed_by"),
            optional_text(_text(row, "closure_note"), field="closure_note"),
        )
        if status in ("closed", "void") and not values[13]:
            raise ValidationError(f"nonconformance {number} is {status} but has no closed_at")
        _terminal_field_upsert(
            imp,
            "quality_nonconformances",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"nonconformance {number}",
            terminal_statuses=("closed", "void"),
            key_field="number",
        )

    imp._each("quality_nonconformances", rows, handle)


def import_quality_corrective_actions(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "status",
        "completed_at",
        "completed_by",
        "completion_note",
        "verified_at",
        "verified_by",
        "verification_note",
    )

    def handle(row: dict[str, Any]) -> None:
        ncr_number = require_code(_text(row, "ncr_number"), field="ncr_number")
        ncr = imp.conn.execute(
            "SELECT * FROM quality_nonconformances WHERE number = ?", (ncr_number,)
        ).fetchone()
        if ncr is None:
            raise NotFoundError("nonconformance", ncr_number)
        title = require_text(_text(row, "title"), field="title")
        owner = require_text(_text(row, "owner"), field="owner")
        due_date = _date(row, "due_date")
        created_at = _timestamp(row, "created_at")
        status = require_choice(
            _text(row, "status", default="open"),
            ("open", "in_progress", "awaiting_verification", "closed", "cancelled"),
            field="status",
        )
        values = (
            status,
            _opt_timestamp(row, "completed_at"),
            optional_text(_text(row, "completed_by"), field="completed_by"),
            optional_text(_text(row, "completion_note"), field="completion_note"),
            _opt_timestamp(row, "verified_at"),
            optional_text(_text(row, "verified_by"), field="verified_by"),
            optional_text(_text(row, "verification_note"), field="verification_note"),
        )
        if status == "closed" and not values[5]:
            raise ValidationError(f"corrective action {title!r} is closed but has no verifier")
        if (
            status == "closed"
            and values[2]
            and values[5].casefold().split() == values[2].casefold().split()
        ):
            raise ValidationError(f"corrective action {title!r} was verified by its completer")
        existing_row = imp.conn.execute(
            "SELECT * FROM quality_corrective_actions WHERE ncr_id = ? "
            "AND title = ? AND owner = ? AND due_date = ? AND created_at = ?",
            (int(ncr["id"]), title, owner, due_date, created_at),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{ncr_number}/{title}@{created_at}"
        if (
            existing is None
            and str(ncr["status"]) in ("closed", "void")
            and not imp.was_created("quality_nonconformances", ncr_number)
        ):
            raise StateError(
                f"nonconformance {ncr_number} is {ncr['status']}; "
                "snapshot import cannot add actions to it"
            )
        _terminal_field_upsert(
            imp,
            "quality_corrective_actions",
            key,
            existing_row,
            fields,
            values,
            label=f"corrective action {title!r}",
            terminal_statuses=("closed", "cancelled"),
            insert_prefix=("ncr_id", "title", "owner", "due_date"),
            insert_suffix=("created_at",),
            insert_values=(int(ncr["id"]), title, owner, due_date, *values, created_at),
        )

    imp._each("quality_corrective_actions", rows, handle)
