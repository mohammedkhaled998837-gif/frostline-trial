"""Temperature mapping studies and the sensor calibration programme.

A mapping study is the evidence that a chamber holds its permitted
band evenly, not just at the one fixed probe. Loggers are placed
around the room (placements), their readings are imported as data
rows inside the study window, and completion computes a verdict:
every placement must reach the study's reading coverage, every
placement mean must sit inside the chamber band, and the spread
between the hottest and coldest placement means must stay within
the study tolerance. The analysis itself lives in
:mod:`frostline.mapping_reports`; this module owns the lifecycle.

The calibration programme lives in
:mod:`frostline.mapping_calibration` and is re-exported here.
Checks run inside the write transaction, like every other service.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record, chamber_filter, chamber_row
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.mapping_schema import require_mapping_schema
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import normalize_ts, now_ts, parse_ts
from frostline.validation import (
    format_temp,
    optional_text,
    require_code,
    require_int_range,
)
from frostline.validation_query import presented_choice_page

STUDY_STATUSES = ("draft", "running", "completed", "cancelled")
VERDICTS = ("pass", "fail")
READING_SOURCES = ("import", "manual")
CALIBRATION_RESULTS = ("pass", "adjusted", "fail")

_audit = audit.entity_recorder("mapping_study", "mapping.study")


def _tolerance(value: int, *, field: str = "tolerance") -> int:
    return require_int_range(value, field=field, minimum=0, maximum=20_000)


def study_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="study number")
    row: sqlite3.Row | None = conn.execute(
        "SELECT s.*, c.code AS chamber_code, c.temp_min_milli AS band_min_milli, "
        "c.temp_max_milli AS band_max_milli, c.target_milli AS band_target_milli "
        "FROM mapping_studies s JOIN chambers c ON c.id = s.chamber_id "
        "WHERE s.number = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("mapping study", normalized)
    return row


def study_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["tolerance"] = format_temp(int(row["tolerance_milli"]))
    record["band_min"] = format_temp(int(row["band_min_milli"]))
    record["band_max"] = format_temp(int(row["band_max_milli"]))
    record["band_target"] = format_temp(int(row["band_target_milli"]))
    return record


def create_study(
    conn: sqlite3.Connection,
    *,
    chamber_code: str,
    window_start: str,
    window_end: str,
    protocol: str = "",
    tolerance_milli: int = 2_000,
    min_readings: int = 1,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Open a draft mapping study for a chamber.

    The window may be planned in the future; readings, not the
    window, are the evidence, and they are checked against it at
    import. A decommissioned chamber cannot be mapped.
    """
    require_mapping_schema(conn)
    if not isinstance(window_start, str) or not isinstance(window_end, str):
        raise ValidationError("study window bounds must be ISO timestamps")
    start_text = normalize_ts(window_start, field="window start")
    end_text = normalize_ts(window_end, field="window end")
    if parse_ts(end_text) <= parse_ts(start_text):
        raise ValidationError("study window end must be after its start")
    clean_protocol = optional_text(protocol, field="protocol", max_length=1000)
    clean_note = optional_text(note, field="note")
    tolerance = _tolerance(tolerance_milli)
    coverage = require_int_range(min_readings, field="min readings", minimum=1, maximum=100_000)
    with db_module.transaction(conn):
        chamber = chamber_row(conn, chamber_code)
        if chamber["status"] == "decommissioned":
            raise StateError(f"chamber {chamber['code']} is decommissioned; it cannot be mapped")
        number = next_document_number(conn, prefix="MAP", table="mapping_studies")
        conn.execute(
            "INSERT INTO mapping_studies (number, chamber_id, protocol, status, "
            "window_start, window_end, tolerance_milli, min_readings, note, created_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?)",
            (
                number,
                chamber["id"],
                clean_protocol,
                start_text,
                end_text,
                tolerance,
                coverage,
                clean_note,
                now_ts(),
            ),
        )
        payload = {"chamber_code": str(chamber["code"]), "tolerance_milli": tolerance}
        _audit(conn, actor, "create", number, payload)
    return get_study(conn, number)


def get_study(conn: sqlite3.Connection, number: str) -> Record:
    require_mapping_schema(conn)
    return study_dict(study_row(conn, number))


def list_studies(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    require_mapping_schema(conn)
    clauses, params = chamber_filter(conn, chamber_code=chamber_code, column="s.chamber_id")
    return presented_choice_page(
        conn,
        "SELECT s.*, c.code AS chamber_code, c.temp_min_milli AS band_min_milli, "
        "c.temp_max_milli AS band_max_milli, c.target_milli AS band_target_milli "
        "FROM mapping_studies s JOIN chambers c ON c.id = s.chamber_id",
        (("s.status", status, STUDY_STATUSES, "study status"),),
        clauses=clauses,
        params=params,
        order_by="s.window_start DESC, s.number DESC",
        limit=limit,
        offset=offset,
        present=study_dict,
    )


# Lifecycle, placement/reading, and calibration names, re-exported
# for one import point.
from frostline.mapping_calibration import (  # noqa: E402
    calibration_dict,
    get_calibration,
    get_calibration_plan,
    list_calibrations,
    record_calibration,
    set_calibration_plan,
)
from frostline.mapping_lifecycle import (  # noqa: E402, F401
    _transition,
    cancel_study,
    complete_study,
    start_study,
)
from frostline.mapping_readings import (  # noqa: E402
    add_placement,
    add_reading,
    import_readings,
    list_placements,
)

__all__ = [
    "CALIBRATION_RESULTS",
    "READING_SOURCES",
    "STUDY_STATUSES",
    "VERDICTS",
    "add_placement",
    "add_reading",
    "calibration_dict",
    "cancel_study",
    "complete_study",
    "create_study",
    "get_calibration",
    "get_calibration_plan",
    "get_study",
    "import_readings",
    "list_calibrations",
    "list_placements",
    "list_studies",
    "record_calibration",
    "set_calibration_plan",
    "start_study",
    "study_dict",
    "study_row",
]
