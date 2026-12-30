"""Mapping reading imports.

Split from :mod:`frostline.mapping` at the placements seam; the
public names are re-exported there so callers have one import point.
Placements live in :mod:`frostline.mapping_placements`, re-exported
below.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import Record
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.mapping import READING_SOURCES, study_row
from frostline.mapping_schema import require_mapping_schema
from frostline.timeutil import normalize_ts, parse_ts
from frostline.validation import require_choice, require_code, require_temp_milli

MAX_READING_ROWS = 100_000

_audit_readings = audit.entity_recorder("mapping_study", "mapping.readings")


def import_readings(
    conn: sqlite3.Connection,
    number: str,
    rows: Iterable[Mapping[str, Any]],
    *,
    source: str = "import",
    actor: str | None = None,
) -> Record:
    """Import reading rows into a running study.

    Each row names a placement ``label``, a ``recorded_at``
    timestamp inside the study window, and ``temp_milli``. The whole
    batch is validated before anything is written, so a bad row
    rejects the file rather than half-importing it; rows already
    present (same placement and timestamp) are counted as
    duplicates and skipped, which makes re-importing a logger file
    safe.
    """
    require_mapping_schema(conn)
    clean_source = require_choice(source, READING_SOURCES, field="reading source")
    if rows is None or isinstance(rows, (str, bytes, Mapping)):
        raise ValidationError("reading rows must be an iterable of mappings")
    prepared: list[tuple[str, str, int]] = []
    for index, row in enumerate(rows, start=1):
        if index > MAX_READING_ROWS:
            raise ValidationError(f"too many reading rows in one import (limit {MAX_READING_ROWS})")
        if not isinstance(row, Mapping):
            raise ValidationError(f"row {index} must be a mapping, got {row!r}")
        label = require_code(row.get("label", ""), field=f"row {index} label")
        recorded_raw = row.get("recorded_at", "")
        if not isinstance(recorded_raw, str):
            raise ValidationError(f"row {index} recorded at must be an ISO timestamp")
        recorded = normalize_ts(recorded_raw, field=f"row {index} recorded at")
        # require_temp_milli rejects non-integers typed at runtime.
        temp = require_temp_milli(
            row.get("temp_milli"),  # type: ignore[arg-type]
            field=f"row {index} temperature",
        )
        prepared.append((label, recorded, temp))
    if not prepared:
        raise ValidationError("no reading rows supplied")
    imported = 0
    duplicates = 0
    with db_module.transaction(conn):
        study = study_row(conn, number)
        if study["status"] != "running":
            raise StateError(
                f"study {study['number']} is {study['status']}; readings import while running"
            )
        placements = {
            str(row["label"]): int(row["id"])
            for row in conn.execute(
                "SELECT id, label FROM mapping_placements WHERE study_id = ?",
                (study["id"],),
            )
        }
        window_start = parse_ts(str(study["window_start"]))
        window_end = parse_ts(str(study["window_end"]))
        for label, recorded, temp in prepared:
            if label not in placements:
                raise NotFoundError("placement", label)
            moment = parse_ts(recorded)
            if moment < window_start or moment > window_end:
                raise ValidationError(
                    f"reading at {recorded} for {label} is outside the study window "
                    f"{study['window_start']} to {study['window_end']}"
                )
            cursor = conn.execute(
                "INSERT OR IGNORE INTO mapping_readings "
                "(study_id, placement_id, recorded_at, temp_milli, source) "
                "VALUES (?, ?, ?, ?, ?)",
                (study["id"], placements[label], recorded, temp, clean_source),
            )
            if cursor.rowcount:
                imported += 1
            else:
                duplicates += 1
        _audit_readings(
            conn,
            actor,
            "import",
            str(study["number"]),
            {"imported": imported, "duplicates": duplicates, "source": clean_source},
        )
    return {
        "study_number": str(study["number"]),
        "imported": imported,
        "duplicates": duplicates,
    }


def add_reading(
    conn: sqlite3.Connection,
    number: str,
    *,
    label: str,
    recorded_at: str,
    temp_milli: int,
    actor: str | None = None,
) -> Record:
    """Record one manual reading; duplicates are refused, not skipped."""
    result = import_readings(
        conn,
        number,
        [{"label": label, "recorded_at": recorded_at, "temp_milli": temp_milli}],
        source="manual",
        actor=actor,
    )
    if result["duplicates"]:
        raise ConflictError(f"a reading for {label} at {recorded_at} already exists")
    return result


# Placements live in ``mapping_placements`` (split for size);
# re-exported here so callers see one module. This import stays at
# the bottom: ``mapping_placements`` reads ``study_row`` back from
# ``frostline.mapping``, whose own bottom import of this module
# must find the reading names above already defined.
from frostline.mapping_placements import _audit_placement as _audit_placement  # noqa: E402, PLC0414
from frostline.mapping_placements import add_placement as add_placement  # noqa: E402, PLC0414
from frostline.mapping_placements import list_placements as list_placements  # noqa: E402, PLC0414
