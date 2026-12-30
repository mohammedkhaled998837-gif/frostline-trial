"""Mapping study placements: placing loggers and listing them.

Split from :mod:`frostline.mapping_readings` at the placements
seam; the public names are re-exported there so callers have one
import point.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record, sensor_row
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.mapping import study_row
from frostline.mapping_schema import require_mapping_schema
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_code, require_int_range

_audit_placement = audit.entity_recorder("mapping_study", "mapping.placement")


def add_placement(
    conn: sqlite3.Connection,
    number: str,
    *,
    label: str,
    sensor_code: str | None = None,
    logger_code: str = "",
    zone: str = "",
    level: str = "",
    height_mm: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Place a logger in a draft or running study.

    A placement names either a registered sensor in the study's
    chamber or a temporary logger code (or both, when a borrowed
    logger sits beside the fixed probe for comparison).
    """
    require_mapping_schema(conn)
    clean_label = require_code(label, field="placement label")
    clean_logger = require_code(logger_code, field="logger code") if logger_code else ""
    clean_zone = optional_text(zone, field="zone", max_length=100)
    clean_level = optional_text(level, field="level", max_length=100)
    clean_note = optional_text(note, field="note")
    clean_height = (
        require_int_range(height_mm, field="height mm", minimum=0, maximum=100_000)
        if height_mm is not None
        else None
    )
    with db_module.transaction(conn):
        study = study_row(conn, number)
        if study["status"] not in ("draft", "running"):
            raise StateError(f"study {study['number']} is {study['status']}; placements are closed")
        sensor_id: int | None = None
        if sensor_code:
            sensor = sensor_row(conn, sensor_code)
            if int(sensor["chamber_id"]) != int(study["chamber_id"]):
                raise ValidationError(
                    f"sensor {sensor['code']} is in chamber {sensor['chamber_code']}, "
                    f"not {study['chamber_code']}"
                )
            if sensor["status"] == "retired":
                raise StateError(f"sensor {sensor['code']} is retired; it cannot map")
            sensor_id = int(sensor["id"])
        existing = conn.execute(
            "SELECT id FROM mapping_placements WHERE study_id = ? AND label = ?",
            (study["id"], clean_label),
        ).fetchone()
        if existing is not None:
            raise ConflictError(
                f"placement {clean_label} already exists in study {study['number']}"
            )
        cursor = conn.execute(
            "INSERT INTO mapping_placements (study_id, sensor_id, label, logger_code, "
            "zone, level, height_mm, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                study["id"],
                sensor_id,
                clean_label,
                clean_logger,
                clean_zone,
                clean_level,
                clean_height,
                clean_note,
                now_ts(),
            ),
        )
        _audit_placement(
            conn,
            actor,
            "add",
            str(study["number"]),
            {"label": clean_label, "sensor_code": sensor_code or ""},
        )
        placement_id = int(cursor.lastrowid or 0)
    return {"id": placement_id, "study_number": str(study["number"]), "label": clean_label}


def list_placements(conn: sqlite3.Connection, number: str) -> list[Record]:
    require_mapping_schema(conn)
    study = study_row(conn, number)
    rows = conn.execute(
        "SELECT p.*, s.code AS sensor_code, "
        "(SELECT COUNT(*) FROM mapping_readings r WHERE r.placement_id = p.id) "
        "AS reading_count "
        "FROM mapping_placements p LEFT JOIN sensors s ON s.id = p.sensor_id "
        "WHERE p.study_id = ? ORDER BY p.label",
        (study["id"],),
    ).fetchall()
    return [row_to_dict(row) for row in rows]
