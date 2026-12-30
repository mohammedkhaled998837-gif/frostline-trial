"""Calibration certificate ledger reads: fetch, present, and list.

Split from :mod:`frostline.mapping_calibration` at the ledger-read
seam; the public names are re-exported there so callers keep one
import point.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import Record, sensor_row
from frostline.errors import NotFoundError
from frostline.mapping_schema import require_mapping_schema
from frostline.render import row_to_dict
from frostline.validation import (
    format_temp,
    pagination_params,
    require_positive_int,
    where_clause,
)


def get_calibration(conn: sqlite3.Connection, calibration_id: int) -> Record:
    require_mapping_schema(conn)
    require_positive_int(calibration_id, field="calibration id")
    row = conn.execute(
        "SELECT k.*, s.code AS sensor_code, c.code AS chamber_code "
        "FROM sensor_calibrations k JOIN sensors s ON s.id = k.sensor_id "
        "JOIN chambers c ON c.id = s.chamber_id WHERE k.id = ?",
        (calibration_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("calibration", calibration_id)
    return calibration_dict(row)


def calibration_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["as_found"] = format_temp(int(row["as_found_milli"]))
    record["as_left"] = format_temp(int(row["as_left_milli"]))
    record["tolerance"] = format_temp(int(row["tolerance_milli"]))
    return record


def list_calibrations(
    conn: sqlite3.Connection,
    *,
    sensor_code: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    require_mapping_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if sensor_code is not None:
        clauses.append("k.sensor_id = ?")
        params.append(int(sensor_row(conn, sensor_code)["id"]))
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT k.*, s.code AS sensor_code, c.code AS chamber_code "  # noqa: S608
        "FROM sensor_calibrations k JOIN sensors s ON s.id = k.sensor_id "
        f"JOIN chambers c ON c.id = s.chamber_id {where} "
        "ORDER BY k.calibrated_at DESC, k.id DESC LIMIT ? OFFSET ?",
        [*params, *pagination_params(limit, offset)],
    ).fetchall()
    return [calibration_dict(row) for row in rows]
