"""Quality / HACCP handlers for snapshot import.

Checklists are keyed by code and items by checklist plus position.
Inspections have no code, so they are keyed by checklist, chamber
or area, scheduled date, and creation timestamp; results and
nonconformances point at an inspection through that same identity.
Retired checklists, completed or cancelled inspections, and closed
or void nonconformances are terminal: identical re-imports
converge, rewrites are refused, and new children cannot be added
under a finished parent this import did not itself create (a
restore into a fresh database creates the parent first).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _flag,
    _int,
    _opt_int,
    _opt_timestamp,
    _optional_code,
    _resolve,
    _resolve_optional,
    _terminal_field_upsert,
    _terminal_guard,
    _text,
    _timestamp,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

# Site-defined severity vocabulary (see quality_common); import
# stores the row's chosen label and assumes no default label.
_SEVERITIES = ("minor", "major", "critical")


def _required_severity(row: dict[str, Any], field: str, existing: str | None) -> str:
    """Severity from the row; never an assumed label.

    A row updating a stored record may omit the severity and keep
    the site-defined label already stored; a new record must state
    it, and the refusal names the missing field.
    """
    severity = _text(row, field)
    if not severity.strip():
        if existing is not None:
            return existing
        raise ValidationError(
            f"{field} is required for a new record: choose a site-defined "
            f"severity ({', '.join(_SEVERITIES)}); no default is assumed"
        )
    return require_choice(severity, _SEVERITIES, field=field)


def _checklist_row(imp: _Importer, code: str) -> Any:
    row = imp.conn.execute("SELECT * FROM quality_checklists WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise NotFoundError("quality checklist", code)
    return row


def _inspection_lookup(
    imp: _Importer,
    *,
    checklist_code: str,
    chamber_code: str,
    area: str,
    scheduled_for: str,
    created_at: str,
) -> Any:
    return imp.conn.execute(
        "SELECT qi.* FROM quality_inspections qi "
        "JOIN quality_checklists qc ON qc.id = qi.checklist_id "
        "LEFT JOIN chambers ch ON ch.id = qi.chamber_id "
        "WHERE qc.code = ? AND COALESCE(ch.code, '') = ? AND qi.area = ? "
        "AND qi.scheduled_for = ? AND qi.created_at = ?",
        (checklist_code, chamber_code, area, scheduled_for, created_at),
    ).fetchone()


def _inspection_key(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        require_code(_text(row, "inspection_checklist_code"), field="inspection_checklist_code"),
        _optional_code(row, "inspection_chamber_code"),
        optional_text(_text(row, "inspection_area"), field="inspection_area"),
        _date(row, "inspection_scheduled_for"),
        _timestamp(row, "inspection_created_at"),
    )


def _inspection_ref(imp: _Importer, row: dict[str, Any]) -> Any:
    """Resolve an inspection reference, or None when unlinked."""
    if not _text(row, "inspection_checklist_code").strip():
        return None
    checklist_code, chamber_code, area, scheduled_for, created_at = _inspection_key(row)
    found = _inspection_lookup(
        imp,
        checklist_code=checklist_code,
        chamber_code=chamber_code,
        area=area,
        scheduled_for=scheduled_for,
        created_at=created_at,
    )
    if found is None:
        raise NotFoundError("quality inspection", f"{checklist_code}@{scheduled_for}")
    return found


def _lot_ref(imp: _Importer, row: dict[str, Any]) -> int | None:
    customer_code = _optional_code(row, "customer_code")
    sku = _optional_code(row, "sku")
    lot_code = _optional_code(row, "lot_code")
    if not (customer_code or sku or lot_code):
        return None
    if not (customer_code and sku and lot_code):
        raise ValidationError("lot reference needs customer_code, sku, and lot_code together")
    product_id = imp._product_id(customer_code, sku)
    return _resolve(
        imp.conn,
        "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?",
        (product_id, lot_code),
        "lot",
        f"{customer_code}/{sku}/{lot_code}",
    )


def _excursion_ref(imp: _Importer, row: dict[str, Any]) -> int | None:
    sensor_code = _optional_code(row, "excursion_sensor_code")
    started_at = _opt_timestamp(row, "excursion_started_at")
    if not sensor_code and not started_at:
        return None
    if not sensor_code or not started_at:
        raise ValidationError(
            "excursion reference needs excursion_sensor_code and excursion_started_at together"
        )
    sensor_id = _resolve(
        imp.conn,
        "SELECT id FROM sensors WHERE code = ?",
        (sensor_code,),
        "sensor",
        sensor_code,
    )
    return _resolve(
        imp.conn,
        "SELECT id FROM excursions WHERE sensor_id = ? AND started_at = ?",
        (sensor_id, started_at),
        "excursion",
        f"{sensor_code}@{started_at}",
    )


def import_quality_checklists(imp: _Importer, rows: list[Any]) -> None:
    fields = ("name", "description", "status")

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="checklist code")
        values = (
            require_text(_text(row, "name"), field="name"),
            optional_text(_text(row, "description"), field="description"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "retired"),
                field="status",
            ),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM quality_checklists WHERE code = ?", (code,)
        ).fetchone()
        _terminal_field_upsert(
            imp,
            "quality_checklists",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"checklist {code}",
            terminal_statuses=("retired",),
            key_field="code",
        )

    imp._each("quality_checklists", rows, handle)


def import_quality_checklist_items(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "prompt",
        "check_type",
        "min_milli",
        "max_milli",
        "unit",
        "severity_on_fail",
        "required",
    )

    def handle(row: dict[str, Any]) -> None:
        checklist_code = require_code(_text(row, "checklist_code"), field="checklist_code")
        checklist = _checklist_row(imp, checklist_code)
        position = require_positive_int(_int(row, "position"), field="position")
        check_type = require_choice(
            _text(row, "check_type", default="boolean"),
            ("boolean", "numeric"),
            field="check_type",
        )
        min_milli = _opt_int(row, "min_milli")
        max_milli = _opt_int(row, "max_milli")
        if check_type == "boolean" and (min_milli is not None or max_milli is not None):
            raise ValidationError(
                f"checklist {checklist_code} item {position}: boolean checks carry no numeric range"
            )
        if min_milli is not None and max_milli is not None and min_milli > max_milli:
            raise ValidationError(f"checklist {checklist_code} item {position}: min exceeds max")
        existing_row = imp.conn.execute(
            "SELECT * FROM quality_checklist_items WHERE checklist_id = ? AND position = ?",
            (int(checklist["id"]), position),
        ).fetchone()
        values = (
            require_text(_text(row, "prompt"), field="prompt"),
            check_type,
            min_milli,
            max_milli,
            optional_text(_text(row, "unit"), field="unit", max_length=30),
            _required_severity(
                row,
                "severity_on_fail",
                str(existing_row["severity_on_fail"]) if existing_row is not None else None,
            ),
            _flag(row, "required"),
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{checklist_code}#{position}"
        if (
            existing is None
            and str(checklist["status"]) == "retired"
            and not imp.was_created("quality_checklists", checklist_code)
        ):
            raise StateError(f"checklist {checklist_code} is retired; no items can be added")
        imp.upsert(
            "quality_checklist_items",
            key,
            existing,
            insert_sql=(
                "INSERT INTO quality_checklist_items (checklist_id, position, "
                "prompt, check_type, min_milli, max_milli, unit, "
                "severity_on_fail, required, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                int(checklist["id"]),
                position,
                *values,
                _timestamp(row, "created_at"),
            ),
            update_sql=(
                "UPDATE quality_checklist_items SET prompt = ?, check_type = ?, "
                "min_milli = ?, max_milli = ?, unit = ?, severity_on_fail = ?, "
                "required = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=_terminal_guard(
                _ParentStatusRow(existing_row, str(checklist["status"])),
                label=f"checklist {checklist_code} item {position}",
                terminal_statuses=("retired",),
                fields=fields,
                values=values,
            ),
        )

    imp._each("quality_checklist_items", rows, handle)


class _ParentStatusRow:
    """Existing child values plus the parent's status, for the guard."""

    def __init__(self, row: Any, status: str) -> None:
        self._row = row
        self._status = status

    def __getitem__(self, field: str) -> Any:
        if field == "status":
            return self._status
        return self._row[field]


def import_quality_inspections(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "status",
        "assigned_to",
        "started_at",
        "completed_at",
        "completed_by",
        "result",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        checklist_code = require_code(_text(row, "checklist_code"), field="checklist_code")
        checklist = _checklist_row(imp, checklist_code)
        chamber_code = _optional_code(row, "chamber_code")
        chamber_id = _resolve_optional(
            imp.conn,
            "SELECT id FROM chambers WHERE code = ?",
            (chamber_code,),
            "chamber",
            chamber_code,
        )
        area = optional_text(_text(row, "area"), field="area")
        if (chamber_id is None) == (not area):
            raise ValidationError("inspection needs exactly one of chamber_code or area")
        scheduled_for = _date(row, "scheduled_for")
        created_at = _timestamp(row, "created_at")
        status = require_choice(
            _text(row, "status", default="scheduled"),
            ("scheduled", "in_progress", "completed", "cancelled"),
            field="status",
        )
        result = require_choice(_text(row, "result"), ("", "pass", "fail"), field="result")
        if status == "completed" and result not in ("pass", "fail"):
            raise ValidationError("completed inspection needs a pass or fail result")
        if status != "completed" and result:
            raise ValidationError(f"inspection is {status}; it cannot carry a result yet")
        values = (
            status,
            optional_text(_text(row, "assigned_to"), field="assigned_to"),
            _opt_timestamp(row, "started_at"),
            _opt_timestamp(row, "completed_at"),
            optional_text(_text(row, "completed_by"), field="completed_by"),
            result,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _inspection_lookup(
            imp,
            checklist_code=checklist_code,
            chamber_code=chamber_code,
            area=area,
            scheduled_for=scheduled_for,
            created_at=created_at,
        )
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{checklist_code}@{scheduled_for}@{created_at}"
        if (
            existing is None
            and str(checklist["status"]) == "retired"
            and status in ("scheduled", "in_progress")
            and not imp.was_created("quality_checklists", checklist_code)
        ):
            raise StateError(f"checklist {checklist_code} is retired; schedule its successor")
        _terminal_field_upsert(
            imp,
            "quality_inspections",
            key,
            existing_row,
            label=f"inspection {key}",
            terminal_statuses=("completed", "cancelled"),
            table="quality_inspections",
            fields=fields,
            values=values,
            insert_prefix=("checklist_id", "chamber_id", "area", "scheduled_for"),
            insert_suffix=("created_at",),
            insert_values=(
                int(checklist["id"]),
                chamber_id,
                area,
                scheduled_for,
                *values,
                created_at,
            ),
        )

    imp._each("quality_inspections", rows, handle)


def import_quality_inspection_results(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "outcome",
        "measured_milli",
        "observed",
        "lot_id",
        "excursion_id",
        "note",
        "recorded_by",
        "recorded_at",
    )

    def handle(row: dict[str, Any]) -> None:
        inspection = _inspection_ref(imp, row)
        if inspection is None:
            raise ValidationError("inspection result needs an inspection reference")
        position = require_positive_int(_int(row, "item_position"), field="item_position")
        item = imp.conn.execute(
            "SELECT * FROM quality_checklist_items WHERE checklist_id = ? AND position = ?",
            (int(inspection["checklist_id"]), position),
        ).fetchone()
        if item is None:
            raise NotFoundError("quality checklist item", f"#{position}")
        outcome = require_choice(_text(row, "outcome"), ("pass", "fail", "na"), field="outcome")
        measured = _opt_int(row, "measured_milli")
        if (
            str(item["check_type"]) == "numeric"
            and outcome in ("pass", "fail")
            and measured is None
        ):
            raise ValidationError(
                f"numeric check at position {position} cannot {outcome} without a measured value"
            )
        if outcome == "na" and int(item["required"]):
            raise ValidationError(f"required check at position {position} cannot be marked na")
        values = (
            outcome,
            measured,
            optional_text(_text(row, "observed"), field="observed"),
            _lot_ref(imp, row),
            _excursion_ref(imp, row),
            optional_text(_text(row, "note"), field="note"),
            optional_text(_text(row, "recorded_by", default="operator"), field="recorded_by")
            or "operator",
            _timestamp(row, "recorded_at"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM quality_inspection_results WHERE inspection_id = ? AND item_id = ?",
            (int(inspection["id"]), int(item["id"])),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"inspection#{int(inspection['id'])}#{position}"
        inspection_key = (
            f"{_text(row, 'inspection_checklist_code').strip().upper()}"
            f"@{_text(row, 'inspection_scheduled_for')}"
            f"@{_timestamp(row, 'inspection_created_at')}"
        )
        if (
            existing is None
            and str(inspection["status"]) in ("completed", "cancelled")
            and not imp.was_created("quality_inspections", inspection_key)
        ):
            raise StateError(
                f"inspection is {inspection['status']}; snapshot import cannot add results to it"
            )
        imp.upsert(
            "quality_inspection_results",
            key,
            existing,
            insert_sql=(
                "INSERT INTO quality_inspection_results (inspection_id, item_id, "
                "outcome, measured_milli, observed, lot_id, excursion_id, note, "
                "recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(inspection["id"]), int(item["id"]), *values),
            update_sql=(
                "UPDATE quality_inspection_results SET outcome = ?, "
                "measured_milli = ?, observed = ?, lot_id = ?, excursion_id = ?, "
                "note = ?, recorded_by = ?, recorded_at = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=_terminal_guard(
                _ParentStatusRow(existing_row, str(inspection["status"])),
                label=f"inspection result at position {position}",
                terminal_statuses=("completed", "cancelled"),
                fields=fields,
                values=values,
            ),
        )

    imp._each("quality_inspection_results", rows, handle)
