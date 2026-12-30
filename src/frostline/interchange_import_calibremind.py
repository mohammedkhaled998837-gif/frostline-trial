"""Calibration reminder handlers for snapshot import (version 29).

A rule is named by its sensor type and an assignment by its
sensor code, the tables' own unique keys. Row shapes are judged
canonical, exactly as the service stores them -- upper-case
codes, a whole-number interval of 1-3650 days, a warning window
of 0-365 days never exceeding the interval, a trimmed note free
of hostile or lookalike text, and a 0/1 enabled flag -- so a
restored rule reminds on the same schedule the source one did.
Nothing here is terminal: deleting a rule or an assignment is
outright and disabling only parks a rule, so rows reconcile
normally under every conflict policy and a parked rule restores
parked. Rules land before assignments, and an assignment must
name a rule that exists (restored earlier in the same document
counts), the rule the service applies at assignment. When the
sensor register is present the assigned sensor must be real (a
retired sensor still restores its recorded assignment; the due
list leaves it off); without the register the code alone is
recorded, as at assignment.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.calibremind_common import _clean_interval, _clean_note, _clean_warn
from frostline.errors import ValidationError
from frostline.holidaypack_common import clean_actor
from frostline.interchange_import_common import (
    _canonical,
    _canonical_stamps,
    _flag,
    _int,
    _text,
)
from frostline.schema_common import tables_present
from frostline.validation import require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _required_int(row: dict[str, Any], field: str) -> int:
    if field not in row:
        raise ValidationError(f"{field} is required, got no {field}")
    return _int(row, field)


def _rule_row(row: dict[str, Any]) -> tuple[Any, ...]:
    sensor_type = _canonical(
        row, "sensor_type", require_code(_text(row, "sensor_type"), field="sensor type")
    )
    interval = _clean_interval(_required_int(row, "interval_days"))
    warn = _clean_warn(_required_int(row, "warn_before_days"), interval)
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    enabled = _flag(row, "enabled", default=1)
    label = f"calibration reminder rule {sensor_type}"
    return (
        sensor_type,
        interval,
        warn,
        note,
        enabled,
        *_canonical_stamps(row, label, clean_actor),
    )


def _assignment_row(row: dict[str, Any]) -> tuple[Any, ...]:
    sensor_code = _canonical(
        row, "sensor_code", require_code(_text(row, "sensor_code"), field="sensor code")
    )
    sensor_type = _canonical(
        row, "sensor_type", require_code(_text(row, "sensor_type"), field="sensor type")
    )
    label = f"calibration reminder assignment {sensor_code}"
    return (sensor_code, sensor_type, *_canonical_stamps(row, label, clean_actor))


def _existing_id(imp: _Importer, sql: str, key: str, label: str) -> int | None:
    rows = imp.conn.execute(sql, (key,)).fetchall()
    if len(rows) > 1:
        raise ValidationError(f"{label} {key} is incoherent: duplicate identity rows")
    return int(rows[0]["id"]) if rows else None


def _require_rule(imp: _Importer, sensor_type: str) -> None:
    rows = imp.conn.execute(
        "SELECT id FROM calibration_reminder_rules WHERE sensor_type = ? COLLATE NOCASE",
        (sensor_type,),
    ).fetchall()
    if not rows:
        raise ValidationError(
            f"calibration reminder assignment names sensor type {sensor_type}, which has "
            "no reminder rule; restore the rule before its assignments"
        )
    if len(rows) > 1:
        raise ValidationError(
            f"calibration reminder rule {sensor_type} is incoherent: duplicate identity rows"
        )


def _require_sensor(imp: _Importer, sensor_code: str) -> None:
    if not tables_present(imp.conn, ("sensors",)):
        return
    rows = imp.conn.execute(
        "SELECT code FROM sensors WHERE code = ? COLLATE NOCASE", (sensor_code,)
    ).fetchall()
    if not rows:
        raise ValidationError(
            f"calibration reminder assignment names sensor {sensor_code}, which is not "
            "in the sensor register; restore the sensor before its assignment"
        )
    if len(rows) > 1:
        raise ValidationError(f"sensor {sensor_code} is incoherent: duplicate identity rows")


def import_calibration_reminder_rules(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _rule_row(row)
        existing_id = _existing_id(
            imp,
            "SELECT id FROM calibration_reminder_rules WHERE sensor_type = ? COLLATE NOCASE",
            str(values[0]),
            "calibration reminder rule",
        )
        imp.upsert(
            "calibration_reminder_rules",
            str(values[0]),
            existing_id,
            insert_sql=(
                "INSERT INTO calibration_reminder_rules (sensor_type, interval_days, "
                "warn_before_days, note, enabled, created_at, created_by, "
                "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE calibration_reminder_rules SET sensor_type = ?, "
                "interval_days = ?, warn_before_days = ?, note = ?, enabled = ?, "
                "created_at = ?, created_by = ?, updated_at = ?, updated_by = ? "
                "WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("calibration_reminder_rules", rows, handle)


def import_calibration_reminder_assignments(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        values = _assignment_row(row)
        _require_rule(imp, str(values[1]))
        _require_sensor(imp, str(values[0]))
        existing_id = _existing_id(
            imp,
            "SELECT id FROM calibration_reminder_assignments WHERE sensor_code = ? COLLATE NOCASE",
            str(values[0]),
            "calibration reminder assignment",
        )
        imp.upsert(
            "calibration_reminder_assignments",
            str(values[0]),
            existing_id,
            insert_sql=(
                "INSERT INTO calibration_reminder_assignments (sensor_code, "
                "sensor_type, created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE calibration_reminder_assignments SET sensor_code = ?, "
                "sensor_type = ?, created_at = ?, created_by = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing_id),
        )

    imp._each("calibration_reminder_assignments", rows, handle)
