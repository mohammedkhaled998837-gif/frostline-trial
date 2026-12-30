"""Fixed-asset read views: row lookup, presentation, get, and list.

Split from :mod:`frostline.assets` (which owns registration,
transfer, and the lifecycle writers); everything here is re-exported
there so callers see one asset register module.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.assets_depreciation import book_value_at
from frostline.assets_schema import require_assets_schema
from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, today_utc
from frostline.validation import require_code, require_date
from frostline.validation_query import add_filter, choice_clause, where_suffix

Connection = sqlite3.Connection
Record = dict[str, Any]

CATEGORIES = ("refrigeration", "handling", "vehicles", "building", "it", "furniture", "other")
STATUSES = ("active", "disposed")

_SELECT = (
    "SELECT a.*, s.code AS site_code FROM fixed_assets a LEFT JOIN sites s ON s.id = a.site_id "
)


def asset_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch an asset row (with site code) by code or raise."""
    normalized = require_code(code, field="asset code")
    row = conn.execute(_SELECT + "WHERE a.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("fixed asset", normalized)
    return row  # type: ignore[no-any-return]


def revaluations_for(conn: Connection, asset_id: int) -> list[Record]:
    rows = conn.execute(
        "SELECT * FROM asset_revaluations WHERE asset_id = ? ORDER BY revalued_on, id",
        (asset_id,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def asset_dict(
    conn: Connection, row: sqlite3.Row, *, as_of: date | None = None, detail: bool = False
) -> Record:
    record = row_to_dict(row)
    when = as_of if as_of is not None else today_utc()
    values = book_value_at(record, revaluations_for(conn, int(row["id"])), when)
    record["as_of"] = format_date(when)
    record.update(values)
    record["fully_depreciated"] = record["status"] == "active" and values[
        "book_value_cents"
    ] <= int(row["salvage_cents"])
    if detail:
        record["revaluations"] = revaluations_for(conn, int(row["id"]))
    return record


def get_asset(conn: Connection, code: str, *, as_of: str | None = None) -> Record:
    require_assets_schema(conn)
    when = require_date(as_of, field="as of") if as_of is not None else None
    return asset_dict(conn, asset_row(conn, code), as_of=when, detail=True)


def list_assets(
    conn: Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    site_code: str | None = None,
    as_of: str | None = None,
) -> list[Record]:
    require_assets_schema(conn)
    when = require_date(as_of, field="as of") if as_of is not None else None
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "a.status", status, STATUSES, field="asset status")
    choice_clause(clauses, params, "a.category", category, CATEGORIES, field="asset category")
    site = require_code(site_code, field="site code") if site_code is not None else None
    add_filter(clauses, params, "s.code = ?", site)
    rows = conn.execute(_SELECT + where_suffix(clauses) + " ORDER BY a.code", params).fetchall()
    return [asset_dict(conn, row, as_of=when) for row in rows]
