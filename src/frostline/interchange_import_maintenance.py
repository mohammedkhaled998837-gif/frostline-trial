"""Maintenance handlers for snapshot import.

Equipment and plans are keyed by code, work orders by number;
calibrations and downtime, which have no code, are keyed by the
sensor or asset they belong to plus their timestamps. Retired
equipment and plans and finished work orders are terminal:
identical re-imports converge, rewrites are refused, and new plans
or work orders cannot be raised against retired equipment this
import did not itself create.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _date,
    _int,
    _opt_date,
    _opt_timestamp,
    _optional_code,
    _resolve_code_optional,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_EQUIPMENT_KINDS = (
    "compressor",
    "evaporator",
    "door",
    "forklift",
    "generator",
    "sensor",
    "other",
)


def _equipment_row(imp: _Importer, code: str) -> Any:
    row = imp.conn.execute("SELECT * FROM maintenance_equipment WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise NotFoundError("equipment", code)
    return row


def _guard_new_child_of_retired(
    imp: _Importer, equipment: Any, *, existing: int | None, what: str
) -> None:
    if (
        existing is None
        and str(equipment["status"]) == "retired"
        and not imp.was_created("maintenance_equipment", str(equipment["code"]))
    ):
        raise StateError(f"equipment {equipment['code']} is retired; {what} cannot be added")


def import_maintenance_equipment(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "name",
        "kind",
        "chamber_id",
        "site_id",
        "status",
        "manufacturer",
        "model",
        "serial_number",
        "installed_on",
        "warranty_until",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="equipment code")
        chamber_code = _optional_code(row, "chamber_code")
        site_code = _optional_code(row, "site_code")
        installed_on = _opt_date(row, "installed_on")
        warranty_until = _opt_date(row, "warranty_until")
        if installed_on and warranty_until and warranty_until < installed_on:
            raise ValidationError(f"equipment {code}: warranty ends before it was installed")
        values = (
            require_text(_text(row, "name"), field="name"),
            require_choice(_text(row, "kind"), _EQUIPMENT_KINDS, field="kind"),
            _resolve_code_optional(imp.conn, "chambers", "chamber", chamber_code),
            _resolve_code_optional(imp.conn, "sites", "site", site_code),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "maintenance", "out_of_service", "retired"),
                field="status",
            ),
            optional_text(_text(row, "manufacturer"), field="manufacturer"),
            optional_text(_text(row, "model"), field="model"),
            optional_text(_text(row, "serial_number"), field="serial_number"),
            installed_on,
            warranty_until,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM maintenance_equipment WHERE code = ?", (code,)
        ).fetchone()
        _terminal_field_upsert(
            imp,
            "maintenance_equipment",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"equipment {code}",
            terminal_statuses=("retired",),
            key_field="code",
        )

    imp._each("maintenance_equipment", rows, handle)


def import_maintenance_plans(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "equipment_id",
        "title",
        "interval_days",
        "checklist",
        "status",
        "last_done_on",
        "next_due_on",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="plan code")
        equipment_code = require_code(_text(row, "equipment_code"), field="equipment_code")
        equipment = _equipment_row(imp, equipment_code)
        values = (
            int(equipment["id"]),
            require_text(_text(row, "title"), field="title"),
            require_positive_int(_int(row, "interval_days"), field="interval_days"),
            optional_text(_text(row, "checklist"), field="checklist"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "paused", "retired"),
                field="status",
            ),
            _opt_date(row, "last_done_on"),
            _date(row, "next_due_on"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM maintenance_plans WHERE code = ?", (code,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_new_child_of_retired(imp, equipment, existing=existing, what="plans")
        _terminal_field_upsert(
            imp,
            "maintenance_plans",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"plan {code}",
            terminal_statuses=("retired",),
            key_field="code",
        )

    imp._each("maintenance_plans", rows, handle)


def import_maintenance_work_orders(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "equipment_id",
        "plan_id",
        "chamber_id",
        "title",
        "description",
        "priority",
        "status",
        "assignee",
        "scheduled_for",
        "started_at",
        "completed_at",
        "completed_by",
        "cost_cents",
        "downtime_minutes",
        "resolution_note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="number")
        equipment_code = _optional_code(row, "equipment_code")
        equipment = _equipment_row(imp, equipment_code) if equipment_code else None
        plan_code = _optional_code(row, "plan_code")
        plan = None
        if plan_code:
            plan = imp.conn.execute(
                "SELECT * FROM maintenance_plans WHERE code = ?", (plan_code,)
            ).fetchone()
            if plan is None:
                raise NotFoundError("maintenance plan", plan_code)
            if equipment is None:
                raise ValidationError(f"work order {number} names a plan but no equipment")
            if int(plan["equipment_id"]) != int(equipment["id"]):
                raise ValidationError(
                    f"work order {number}: plan {plan_code} belongs to different equipment"
                )
        chamber_code = _optional_code(row, "chamber_code")
        chamber_id = _resolve_code_optional(imp.conn, "chambers", "chamber", chamber_code)
        status = require_choice(
            _text(row, "status", default="open"),
            ("open", "in_progress", "done", "cancelled"),
            field="status",
        )
        completed_at = _opt_timestamp(row, "completed_at")
        if status == "done" and not completed_at:
            raise ValidationError(f"work order {number} is done but has no completed_at")
        values = (
            int(equipment["id"]) if equipment is not None else None,
            int(plan["id"]) if plan is not None else None,
            chamber_id,
            require_text(_text(row, "title"), field="title"),
            optional_text(_text(row, "description"), field="description"),
            require_choice(
                _text(row, "priority", default="normal"),
                ("low", "normal", "high", "urgent"),
                field="priority",
            ),
            status,
            optional_text(_text(row, "assignee"), field="assignee"),
            _opt_date(row, "scheduled_for"),
            _opt_timestamp(row, "started_at"),
            completed_at,
            optional_text(_text(row, "completed_by"), field="completed_by"),
            require_non_negative_int(_int(row, "cost_cents"), field="cost_cents"),
            require_non_negative_int(_int(row, "downtime_minutes"), field="downtime_minutes"),
            optional_text(_text(row, "resolution_note"), field="resolution_note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM maintenance_work_orders WHERE number = ?", (number,)
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        if equipment is not None:
            _guard_new_child_of_retired(imp, equipment, existing=existing, what="work orders")
        _terminal_field_upsert(
            imp,
            "maintenance_work_orders",
            number,
            existing_row,
            fields,
            values,
            row,
            label=f"work order {number}",
            terminal_statuses=("done", "cancelled"),
            key_field="number",
        )

    imp._each("maintenance_work_orders", rows, handle)


def import_maintenance_calibrations(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        sensor_code = require_code(_text(row, "sensor_code"), field="sensor_code")
        sensor = imp.conn.execute("SELECT * FROM sensors WHERE code = ?", (sensor_code,)).fetchone()
        if sensor is None:
            raise NotFoundError("sensor", sensor_code)
        calibrated_at = _timestamp(row, "calibrated_at")
        due_at = _timestamp(row, "due_at")
        if due_at <= calibrated_at:
            raise ValidationError(
                f"calibration for {sensor_code}: due_at must follow calibrated_at"
            )
        values = (
            due_at,
            optional_text(_text(row, "calibrated_by", default="operator"), field="calibrated_by")
            or "operator",
            optional_text(_text(row, "certificate_ref"), field="certificate_ref"),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM maintenance_calibrations WHERE sensor_id = ? "
            "AND calibrated_at = ? AND certificate_ref = ?",
            (int(sensor["id"]), calibrated_at, values[2]),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{sensor_code}@{calibrated_at}"
        if (
            existing is None
            and str(sensor["status"]) == "retired"
            and not imp.was_created("sensors", sensor_code)
        ):
            raise StateError(f"sensor {sensor_code} is retired and cannot be calibrated")
        imp.upsert(
            "maintenance_calibrations",
            key,
            existing,
            insert_sql=(
                "INSERT INTO maintenance_calibrations (sensor_id, calibrated_at, "
                "due_at, calibrated_by, certificate_ref, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                int(sensor["id"]),
                calibrated_at,
                *values,
                _timestamp(row, "created_at"),
            ),
            update_sql=(
                "UPDATE maintenance_calibrations SET due_at = ?, "
                "calibrated_by = ?, certificate_ref = ?, note = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("maintenance_calibrations", rows, handle)


def import_maintenance_downtime(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        equipment_code = _optional_code(row, "equipment_code")
        equipment = _equipment_row(imp, equipment_code) if equipment_code else None
        chamber_code = _optional_code(row, "chamber_code")
        chamber_id = _resolve_code_optional(imp.conn, "chambers", "chamber", chamber_code)
        if equipment is None and chamber_id is None:
            raise ValidationError("downtime needs equipment_code or chamber_code")
        work_number = _optional_code(row, "work_order_number")
        work_order_id: int | None = None
        if work_number:
            work = imp.conn.execute(
                "SELECT * FROM maintenance_work_orders WHERE number = ?",
                (work_number,),
            ).fetchone()
            if work is None:
                raise NotFoundError("work order", work_number)
            if (
                equipment is not None
                and work["equipment_id"] is not None
                and int(work["equipment_id"]) != int(equipment["id"])
            ):
                raise ValidationError(
                    f"downtime work order {work_number} belongs to different equipment"
                )
            work_order_id = int(work["id"])
        started_at = _timestamp(row, "started_at")
        ended_at = _opt_timestamp(row, "ended_at")
        if ended_at and ended_at < started_at:
            raise ValidationError("downtime ended_at is before started_at")
        created_at = _timestamp(row, "created_at")
        values = (
            ended_at,
            require_text(_text(row, "reason"), field="reason"),
            optional_text(_text(row, "reported_by", default="operator"), field="reported_by")
            or "operator",
        )
        equipment_id = int(equipment["id"]) if equipment is not None else None
        existing_row = imp.conn.execute(
            "SELECT * FROM maintenance_downtime WHERE "
            "COALESCE(equipment_id, 0) = COALESCE(?, 0) "
            "AND COALESCE(chamber_id, 0) = COALESCE(?, 0) "
            "AND started_at = ? AND reason = ? AND created_at = ?",
            (equipment_id, chamber_id, started_at, values[1], created_at),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{equipment_code or chamber_code}@{started_at}@{created_at}"
        imp.upsert(
            "maintenance_downtime",
            key,
            existing,
            insert_sql=(
                "INSERT INTO maintenance_downtime (equipment_id, chamber_id, "
                "work_order_id, started_at, ended_at, reason, reported_by, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(
                equipment_id,
                chamber_id,
                work_order_id,
                started_at,
                *values,
                created_at,
            ),
            update_sql=(
                "UPDATE maintenance_downtime SET ended_at = ?, reason = ?, "
                "reported_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("maintenance_downtime", rows, handle)
