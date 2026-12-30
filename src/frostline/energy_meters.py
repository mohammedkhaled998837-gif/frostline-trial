"""Energy meter lookup and listing.

Split from :mod:`frostline.energy` (which owns meter registration
and retirement and re-exports these names) so each module stays
reviewable. Rows are enriched with chamber/site codes and the
latest reading summary.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.energy_schema import require_energy_schema
from frostline.energy_values import format_kwh
from frostline.errors import NotFoundError, ValidationError
from frostline.render import row_to_dict
from frostline.validation import add_filter, choice_clause, require_code, where_suffix

Connection = sqlite3.Connection
Record = dict[str, Any]

METER_STATUSES = ("active", "retired")
MAX_LIMIT = 1000

_METER_SELECT = (
    "SELECT m.*, c.code AS chamber_code, c.kind AS chamber_kind, "
    "s.code AS site_code, "
    "(SELECT COUNT(*) FROM energy_meter_readings r WHERE r.meter_id = m.id) "
    "AS reading_count, "
    "(SELECT MAX(r.read_at) FROM energy_meter_readings r WHERE r.meter_id = m.id) "
    "AS last_read_at, "
    "(SELECT r.cumulative_milli_kwh FROM energy_meter_readings r "
    "WHERE r.meter_id = m.id ORDER BY r.read_at DESC, r.id DESC LIMIT 1) "
    "AS last_cumulative_milli_kwh "
    "FROM energy_meters m "
    "LEFT JOIN chambers c ON c.id = m.chamber_id "
    "LEFT JOIN sites s ON s.id = m.site_id "
)


def _limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"limit must be a positive whole number, got {value!r}")
    return min(value, MAX_LIMIT)


def meter_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch an enriched meter row by code or raise NotFoundError."""
    normalized = require_code(code, field="meter code")
    row = conn.execute(_METER_SELECT + "WHERE m.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("energy meter", normalized)
    return row  # type: ignore[no-any-return]


def meter_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["scope"] = "chamber" if row["chamber_id"] is not None else "site"
    last = row["last_cumulative_milli_kwh"]
    record["last_cumulative_kwh"] = format_kwh(int(last)) if last is not None else None
    return record


def get_meter(conn: Connection, code: str) -> Record:
    require_energy_schema(conn)
    return meter_dict(meter_row(conn, code))


def list_meters(
    conn: Connection,
    *,
    status: str | None = None,
    chamber_code: str | None = None,
    site_code: str | None = None,
    limit: int = 100,
) -> list[Record]:
    require_energy_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "m.status", status, METER_STATUSES, field="meter status")
    chamber = require_code(chamber_code, field="chamber code") if chamber_code is not None else None
    add_filter(clauses, params, "c.code = ?", chamber)
    site = require_code(site_code, field="site code") if site_code is not None else None
    add_filter(clauses, params, "s.code = ?", site)
    params.append(_limit(limit))
    rows = conn.execute(
        _METER_SELECT + where_suffix(clauses) + " ORDER BY m.code LIMIT ?", params
    ).fetchall()
    return [meter_dict(row) for row in rows]
