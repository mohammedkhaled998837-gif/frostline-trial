"""Mapping handlers for snapshot import (format version 10).

Studies are keyed by number, placements by study and label,
readings by placement and recorded time, calibration plans by
sensor code, and certificates by sensor and certificate reference.
A completed or cancelled study is terminal: an identical re-import
converges, any rewrite is refused, and new placements or readings
cannot land under a pre-existing finished study. Validation
mirrors the mapping service; completed studies are re-analysed.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _existing_row,
    _field_upsert,
    _flag,
    _guard_child,
    _history_field_upsert,
    _int,
    _opt_int,
    _opt_timestamp,
    _optional_code,
    _parent_row,
    _required_timestamp,
    _terminal_field_upsert,
    _text,
    _timestamp,
)
from frostline.mapping import CALIBRATION_RESULTS, READING_SOURCES, STUDY_STATUSES, VERDICTS
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_TERMINAL_STUDIES = ("completed", "cancelled")
_MAX_TOLERANCE_MILLI = 20_000
_MAX_ERROR_MILLI = 20_000
_MAX_TEMP_MILLI = 80_000


def _tolerance(row: dict[str, Any], field: str = "tolerance_milli", default: int = 0) -> int:
    return require_int_range(
        _int(row, field, default=default),
        field=field.replace("_", " "),
        minimum=0,
        maximum=_MAX_TOLERANCE_MILLI,
    )


def _study_parent(imp: _Importer, row: dict[str, Any]) -> Any:
    number = require_code(_text(row, "study_number"), field="study number")
    return _parent_row(imp.conn, "mapping_studies", "number", number, "mapping study")


def _sensor_parent(imp: _Importer, code: str) -> Any:
    return _parent_row(imp.conn, "sensors", "code", code, "sensor")


def _identical(existing_row: Any, fields: tuple[str, ...], values: tuple[Any, ...]) -> bool:
    return existing_row is not None and values == tuple(existing_row[f] for f in fields)


def _guard_study_child(
    imp: _Importer, study: Any, existing_row: Any, fields: tuple[str, ...], values: tuple[Any, ...]
) -> None:
    """Placements and readings cannot land under a finished study."""
    _guard_child(
        imp,
        parent_entity="mapping_studies",
        parent_key=str(study["number"]),
        parent_status=str(study["status"]),
        terminal_statuses=_TERMINAL_STUDIES,
        label=f"study {study['number']} is {study['status']}",
        existing_row=existing_row,
        fields=fields,
        incoming=values,
    )


def _guard_retired_sensor(
    imp: _Importer, sensor: Any, *, identical: bool, existing: int | None, what: str
) -> None:
    if (
        str(sensor["status"]) == "retired"
        and not imp.was_created("sensors", str(sensor["code"]))
        and not identical
        and (existing is None or imp.on_conflict == "update")
    ):
        raise StateError(f"sensor {sensor['code']} is retired; {what}")


def import_mapping_studies(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "chamber_id",
        "protocol",
        "status",
        "window_start",
        "window_end",
        "tolerance_milli",
        "min_readings",
        "verdict",
        "started_at",
        "completed_at",
        "cancelled_at",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="study number")
        chamber_code = require_code(_text(row, "chamber_code"), field="chamber code")
        chamber = _parent_row(imp.conn, "chambers", "code", chamber_code, "chamber")
        status = require_choice(
            _text(row, "status", default="draft"), STUDY_STATUSES, field="status"
        )
        window_start = _required_timestamp(row, "window_start")
        window_end = _required_timestamp(row, "window_end")
        if parse_ts(window_end) <= parse_ts(window_start):
            raise ValidationError(f"study {number} window ends before it starts")
        verdict = _text(row, "verdict").strip().lower()
        if verdict:
            verdict = require_choice(verdict, VERDICTS, field="verdict")
        started_at = _opt_timestamp(row, "started_at")
        completed_at = _opt_timestamp(row, "completed_at")
        cancelled_at = _opt_timestamp(row, "cancelled_at")
        stamps = {
            "draft": (False, False, False),
            "running": (True, False, False),
            "completed": (True, True, False),
            "cancelled": (None, False, True),
        }[status]
        actual = (bool(started_at), bool(completed_at), bool(cancelled_at))
        if any(want is not None and want != got for want, got in zip(stamps, actual, strict=True)):
            raise ValidationError(f"study {number} is {status} but its lifecycle stamps disagree")
        if (status == "completed") != bool(verdict):
            raise ValidationError(f"study {number} is {status} but its verdict disagrees")
        values = (
            int(chamber["id"]),
            optional_text(_text(row, "protocol"), field="protocol", max_length=1000),
            status,
            window_start,
            window_end,
            _tolerance(row, default=2000),
            require_int_range(
                _int(row, "min_readings", default=1),
                field="min readings",
                minimum=1,
                maximum=10_000_000,
            ),
            verdict,
            started_at,
            completed_at,
            cancelled_at,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = _existing_row(imp.conn, "mapping_studies", "number", number)
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = _identical(existing_row, fields, values)
        if (
            str(chamber["status"]) == "decommissioned"
            and status not in _TERMINAL_STUDIES
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise StateError(f"chamber {chamber_code} is decommissioned; it cannot be mapped")
        _terminal_field_upsert(
            imp,
            "mapping_studies",
            number,
            existing_row,
            table="mapping_studies",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            insert_suffix=("created_at",),
            insert_values=(number, *values, _timestamp(row, "created_at")),
            label=f"study {number}",
            terminal_statuses=_TERMINAL_STUDIES,
        )

    imp._each("mapping_studies", rows, handle)


def import_mapping_placements(imp: _Importer, rows: list[Any]) -> None:
    fields = ("sensor_id", "logger_code", "zone", "level", "height_mm", "note")

    def handle(row: dict[str, Any]) -> None:
        study = _study_parent(imp, row)
        label = require_code(_text(row, "label"), field="placement label")
        sensor_code = _optional_code(row, "sensor_code")
        sensor = _sensor_parent(imp, sensor_code) if sensor_code else None
        if sensor is not None and int(sensor["chamber_id"]) != int(study["chamber_id"]):
            raise ValidationError(
                f"sensor {sensor_code} is not in the chamber study {study['number']} maps"
            )
        logger_code = _optional_code(row, "logger_code")
        height = _opt_int(row, "height_mm")
        if height is not None:
            height = require_int_range(height, field="height mm", minimum=0, maximum=100_000)
        values = (
            int(sensor["id"]) if sensor is not None else None,
            logger_code,
            optional_text(_text(row, "zone"), field="zone", max_length=100),
            optional_text(_text(row, "level"), field="level", max_length=100),
            height,
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM mapping_placements WHERE study_id = ? AND label = ?",
            (int(study["id"]), label),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = _identical(existing_row, fields, values)
        if (
            sensor is not None
            and str(sensor["status"]) == "retired"
            and not imp.was_created("mapping_studies", str(study["number"]))
            and not imp.was_created("sensors", sensor_code)
            and not identical
            and (existing is None or imp.on_conflict == "update")
        ):
            raise StateError(f"sensor {sensor_code} is retired; it cannot map")
        _guard_study_child(imp, study, existing_row, fields, values)
        _field_upsert(
            imp,
            "mapping_placements",
            f"{study['number']}/{label}",
            existing,
            table="mapping_placements",
            fields=fields,
            values=values,
            insert_prefix=("study_id", "label"),
            insert_suffix=("created_at",),
            insert_values=(int(study["id"]), label, *values, _timestamp(row, "created_at")),
        )

    imp._each("mapping_placements", rows, handle)


def import_mapping_readings(imp: _Importer, rows: list[Any]) -> None:
    fields = ("temp_milli", "source")

    def handle(row: dict[str, Any]) -> None:
        study = _study_parent(imp, row)
        label = require_code(_text(row, "placement_label"), field="placement label")
        placement = imp.conn.execute(
            "SELECT * FROM mapping_placements WHERE study_id = ? AND label = ?",
            (int(study["id"]), label),
        ).fetchone()
        if placement is None:
            raise NotFoundError("placement", f"{study['number']}/{label}")
        recorded_at = _required_timestamp(row, "recorded_at")
        if not str(study["window_start"]) <= recorded_at <= str(study["window_end"]):
            raise ValidationError(
                f"reading at {recorded_at} for {label} is outside the study window "
                f"{study['window_start']} to {study['window_end']}"
            )
        values = (
            require_int_range(
                _int(row, "temp_milli"),
                field="temperature",
                minimum=-_MAX_TEMP_MILLI,
                maximum=_MAX_TEMP_MILLI,
            ),
            require_choice(_text(row, "source", default="import"), READING_SOURCES, field="source"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM mapping_readings WHERE placement_id = ? AND recorded_at = ?",
            (int(placement["id"]), recorded_at),
        ).fetchone()
        _guard_study_child(imp, study, existing_row, fields, values)
        _history_field_upsert(
            imp,
            "mapping_readings",
            f"{study['number']}/{label}@{recorded_at}",
            existing_row,
            table="mapping_readings",
            fields=fields,
            values=values,
            insert_prefix=("study_id", "placement_id", "recorded_at"),
            insert_values=(int(study["id"]), int(placement["id"]), recorded_at, *values),
            label=f"reading {label} at {recorded_at}",
        )

    imp._each("mapping_readings", rows, handle)


def validate_mapping_coherence(imp: _Importer, rows: list[Any]) -> None:
    """Re-analyse completed studies this import created.

    The verdict is derived from the evidence, never asserted: a
    restored study whose placements lack coverage, or whose means
    spread or sit outside the chamber band differently than its
    stamped verdict claims, is a document the service could never
    have produced.
    """
    from frostline import mapping_reports  # noqa: PLC0415  (reports build on services)

    for row in rows:
        if not isinstance(row, dict):
            continue
        number = _text(row, "number").strip().upper()
        if not number or not imp.was_created("mapping_studies", number):
            continue
        study = _existing_row(imp.conn, "mapping_studies", "number", number)
        if study is None or str(study["status"]) != "completed":
            continue
        analysis = mapping_reports.analyse_study(imp.conn, number)
        if not analysis["coverage_met"]:
            imp.errors.append(
                {
                    "entity": "mapping_studies",
                    "key": number,
                    "error": f"study {number} completed without reading coverage: "
                    + "; ".join(str(reason) for reason in analysis["reasons"]),
                }
            )
        elif str(analysis["verdict"]) != str(study["verdict"]):
            imp.errors.append(
                {
                    "entity": "mapping_studies",
                    "key": number,
                    "error": f"study {number} verdict {study['verdict']} disagrees with "
                    f"the imported evidence ({analysis['verdict']})",
                }
            )


def import_sensor_calibration_plans(imp: _Importer, rows: list[Any]) -> None:
    fields = ("interval_days", "tolerance_milli", "provider", "active", "note", "updated_at")

    def handle(row: dict[str, Any]) -> None:
        sensor_code = require_code(_text(row, "sensor_code"), field="sensor code")
        sensor = _sensor_parent(imp, sensor_code)
        missing = [
            field for field in ("interval_days", "tolerance_milli") if row.get(field) is None
        ]
        if missing:
            raise ValidationError(
                f"calibration plan for sensor {sensor_code} is missing "
                f"{' and '.join(missing)}: state the interval and tolerance "
                "from the manufacturer guidance or the site HACCP plan; "
                "no default is assumed"
            )
        values = (
            require_int_range(
                _int(row, "interval_days"),
                field="interval days",
                minimum=1,
                maximum=3650,
            ),
            _tolerance(row),
            optional_text(_text(row, "provider"), field="provider", max_length=200),
            _flag(row, "active"),
            optional_text(_text(row, "note"), field="note"),
            _timestamp(row, "updated_at"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM sensor_calibration_plans WHERE sensor_id = ?",
            (int(sensor["id"]),),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = _identical(existing_row, fields, values)
        _guard_retired_sensor(
            imp, sensor, identical=identical, existing=existing, what="it needs no plan"
        )
        _field_upsert(
            imp,
            "sensor_calibration_plans",
            sensor_code,
            existing,
            table="sensor_calibration_plans",
            fields=fields,
            values=values,
            insert_prefix=("sensor_id",),
            insert_suffix=("created_at",),
            insert_split=5,
            insert_values=(
                int(sensor["id"]),
                *values[:5],
                _timestamp(row, "created_at"),
                values[5],
            ),
        )

    imp._each("sensor_calibration_plans", rows, handle)


def import_sensor_calibrations(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "calibrated_at",
        "due_at",
        "interval_days",
        "as_found_milli",
        "as_left_milli",
        "tolerance_milli",
        "result",
        "provider",
        "note",
    )

    def handle(row: dict[str, Any]) -> None:
        sensor_code = require_code(_text(row, "sensor_code"), field="sensor code")
        sensor = _sensor_parent(imp, sensor_code)
        reference = require_text(
            _text(row, "certificate_ref"), field="certificate reference", max_length=100
        )
        calibrated_at = _required_timestamp(row, "calibrated_at")
        interval = require_int_range(
            _int(row, "interval_days"), field="interval days", minimum=1, maximum=3650
        )
        due_at = _required_timestamp(row, "due_at")
        expected_due = format_ts(parse_ts(calibrated_at) + timedelta(days=interval))
        if due_at != expected_due:
            raise ValidationError(
                f"certificate {reference} due {due_at} disagrees with "
                f"calibrated {calibrated_at} plus {interval} days ({expected_due})"
            )
        as_found = require_int_range(
            _int(row, "as_found_milli"),
            field="as-found error",
            minimum=-_MAX_ERROR_MILLI,
            maximum=_MAX_ERROR_MILLI,
        )
        as_left = require_int_range(
            _int(row, "as_left_milli"),
            field="as-left error",
            minimum=-_MAX_ERROR_MILLI,
            maximum=_MAX_ERROR_MILLI,
        )
        if row.get("tolerance_milli") is None:
            raise ValidationError(
                f"certificate {reference} for sensor {sensor_code} is missing "
                "tolerance_milli: state the tolerance the certificate was "
                "judged against; no default is assumed"
            )
        tolerance = _tolerance(row)
        if abs(as_left) > tolerance:
            derived = "fail"
        elif abs(as_found) > tolerance:
            derived = "adjusted"
        else:
            derived = "pass"
        result = require_choice(_text(row, "result"), CALIBRATION_RESULTS, field="result")
        if result != derived:
            raise ValidationError(
                f"certificate {reference} result {result} disagrees with "
                f"its errors against tolerance ({derived})"
            )
        values = (
            calibrated_at,
            due_at,
            interval,
            as_found,
            as_left,
            tolerance,
            result,
            optional_text(_text(row, "provider"), field="provider", max_length=200),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM sensor_calibrations WHERE sensor_id = ? AND certificate_ref = ?",
            (int(sensor["id"]), reference),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        identical = _identical(existing_row, fields, values)
        _guard_retired_sensor(
            imp, sensor, identical=identical, existing=existing, what="it cannot be calibrated"
        )
        _history_field_upsert(
            imp,
            "sensor_calibrations",
            f"{sensor_code}/{reference}",
            existing_row,
            table="sensor_calibrations",
            fields=fields,
            values=values,
            insert_prefix=("sensor_id", "certificate_ref"),
            insert_suffix=("created_at",),
            insert_values=(int(sensor["id"]), reference, *values, _timestamp(row, "created_at")),
            label=f"certificate {reference}",
        )

    imp._each("sensor_calibrations", rows, handle)
