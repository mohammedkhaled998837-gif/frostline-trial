"""Sensor and excursion handlers for snapshot import.

Split out of :mod:`frostline.interchange_import_master`, which
re-exports them so the importer keeps one import site. A retired
sensor and a resolved excursion are terminal under the ``update``
conflict policy, mirroring the services.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import _int, _opt_timestamp, _resolve_code
from frostline.interchange_import_guards import (
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.validation import optional_text, require_code, require_temp_milli
from frostline.validation_filters import require_choice

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_sensors(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "chamber_id",
        "name",
        "installed_at",
        "last_calibrated_at",
        "calibration_due_at",
        "status",
    )

    def handle(row: dict[str, Any]) -> None:
        code = require_code(_text(row, "code"), field="sensor code")
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber_code")
        chamber_id = _resolve_code(imp.conn, "chambers", "chamber", chamber_code)
        values = (
            chamber_id,
            optional_text(_text(row, "name"), field="name"),
            _opt_timestamp(row, "installed_at"),
            _opt_timestamp(row, "last_calibrated_at"),
            _opt_timestamp(row, "calibration_due_at"),
            require_choice(
                _text(row, "status", default="active"),
                ("active", "faulty", "retired"),
                field="status",
            ),
        )
        existing_row = imp.conn.execute("SELECT * FROM sensors WHERE code = ?", (code,)).fetchone()
        _terminal_field_upsert(
            imp,
            "sensors",
            code,
            existing_row,
            fields,
            values,
            row,
            label=f"sensor {code}",
            terminal_statuses=("retired",),
            key_field="code",
        )

    imp._each("sensors", rows, handle)


def import_excursions(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "chamber_id",
        "ended_at",
        "peak_milli",
        "direction",
        "severity",
        "status",
        "acknowledged_by",
        "acknowledged_at",
        "resolved_by",
        "resolution_note",
    )

    def handle(row: dict[str, Any]) -> None:
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber_code")
        sensor_code = require_code(_text(row, "sensor_code"), field="sensor_code")
        chamber_id = _resolve_code(imp.conn, "chambers", "chamber", chamber_code)
        sensor_id = _resolve_code(imp.conn, "sensors", "sensor", sensor_code)
        started_at = _timestamp(row, "started_at")
        values = (
            chamber_id,
            _opt_timestamp(row, "ended_at"),
            require_temp_milli(_int(row, "peak_milli"), field="peak_milli"),
            require_choice(_text(row, "direction"), ("above", "below"), field="direction"),
            require_choice(
                _text(row, "severity"),
                ("minor", "major", "critical", "ungraded"),
                field="severity",
            ),
            require_choice(
                _text(row, "status", default="open"),
                ("open", "acknowledged", "resolved"),
                field="status",
            ),
            optional_text(_text(row, "acknowledged_by"), field="acknowledged_by"),
            _opt_timestamp(row, "acknowledged_at"),
            optional_text(_text(row, "resolved_by"), field="resolved_by"),
            optional_text(_text(row, "resolution_note"), field="resolution_note"),
        )
        if values[1] and values[1] < started_at:
            raise ValidationError(
                f"excursion {sensor_code}@{started_at}: ended_at is before started_at"
            )
        existing_row = imp.conn.execute(
            "SELECT * FROM excursions WHERE sensor_id = ? AND started_at = ?",
            (sensor_id, started_at),
        ).fetchone()
        key = f"{sensor_code}@{started_at}"
        _terminal_field_upsert(
            imp,
            "excursions",
            key,
            existing_row,
            label=f"excursion {key}",
            terminal_statuses=("resolved",),
            table="excursions",
            fields=fields,
            values=values,
            insert_prefix=("sensor_id", "started_at"),
            insert_values=(sensor_id, started_at, *values),
        )

    imp._each("excursions", rows, handle)
