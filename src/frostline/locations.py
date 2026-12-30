"""Storage locations: the slots stock physically sits in.

A location is one addressable slot inside a chamber — a pallet bay, a
shelf, a bulk floor area, a quarantine cage, or a dock staging lane.
Locations are identified by an operator-facing code (``A-01-2``) that
is unique across the whole site, so a code shouted across the freezer
or typed on a handheld never needs a chamber qualifier.

Capacity is expressed in product units. A capacity of zero means the
slot is *uncapacitated*: bulk floors and dock lanes hold whatever is
put there, and the system reports occupancy without inventing a limit.
Every capacity check in Frostline treats zero that way.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    choice_clause,
    optional_text,
    presented_page,
    require_choice,
    require_code,
    require_non_negative_int,
)

LOCATION_KINDS = ("pallet", "shelf", "bulk", "quarantine", "dock")
LOCATION_STATUSES = ("active", "blocked", "decommissioned")

# A single bulk-create may lay out a whole chamber, but a typo in a
# range (racks 1-4000) should fail fast instead of filling the database.
MAX_BULK_LOCATIONS = 5000

_audit = audit.entity_recorder("location", "location")

_SELECT = """
SELECT l.*, c.code AS chamber_code, c.kind AS chamber_kind,
       COALESCE(s.units_stored, 0) AS units_stored,
       COALESCE(s.units_reserved, 0) AS units_reserved,
       COALESCE(s.lot_count, 0) AS lot_count
FROM locations l
JOIN chambers c ON c.id = l.chamber_id
LEFT JOIN (
    SELECT location_id,
           SUM(qty_units) AS units_stored,
           SUM(reserved_units) AS units_reserved,
           COUNT(DISTINCT CASE WHEN qty_units > 0 THEN lot_id END) AS lot_count
    FROM stock
    GROUP BY location_id
) s ON s.location_id = l.id
"""

_ORDER = "ORDER BY l.aisle, l.rack, l.level, l.position, l.code"


def _enrich(row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    stored = int(record["units_stored"])
    reserved = int(record["units_reserved"])
    capacity = int(record["capacity_units"])
    record["units_available"] = stored - reserved
    # Zero capacity means uncapacitated: there is no free-space number
    # to report, and None says so honestly in JSON and in tables.
    record["free_capacity"] = None if capacity == 0 else capacity - stored
    record["utilization_percent"] = None if capacity == 0 else round(100.0 * stored / capacity, 1)
    return record


def _chamber_row(conn: sqlite3.Connection, chamber_code: str) -> sqlite3.Row:
    code = require_code(chamber_code, field="chamber code")
    row = conn.execute("SELECT * FROM chambers WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise NotFoundError("chamber", code)
    return row  # type: ignore[no-any-return]


def require_location(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a location row by code (any case) or raise NotFoundError."""
    normalized = require_code(code, field="location code")
    row = conn.execute("SELECT * FROM locations WHERE code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("location", normalized)
    return row  # type: ignore[no-any-return]


def get_location(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """One location with chamber and occupancy figures."""
    normalized = require_code(code, field="location code")
    row = conn.execute(f"{_SELECT} WHERE l.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("location", normalized)
    return _enrich(row)


def list_locations(
    conn: sqlite3.Connection,
    *,
    chamber_code: str | None = None,
    kind: str | None = None,
    status: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Locations in walk order (aisle, rack, level, position)."""
    clauses: list[str] = []
    params: list[object] = []
    if chamber_code is not None:
        chamber = _chamber_row(conn, chamber_code)
        clauses.append("l.chamber_id = ?")
        params.append(int(chamber["id"]))
    choice_clause(clauses, params, "l.kind", kind, LOCATION_KINDS, field="location kind")
    choice_clause(clauses, params, "l.status", status, LOCATION_STATUSES, field="location status")
    return presented_page(
        conn,
        _SELECT,
        clauses,
        params,
        order_by="l.aisle, l.rack, l.level, l.position, l.code",
        limit=limit,
        offset=offset,
        present=_enrich,
    )


def create_location(
    conn: sqlite3.Connection,
    *,
    chamber_code: str,
    code: str,
    kind: str = "pallet",
    capacity_units: int = 0,
    aisle: str = "",
    rack: str = "",
    level: str = "",
    position: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create one location in a chamber.

    ``capacity_units`` of zero means uncapacitated (bulk floors, dock
    lanes); any positive value is a hard unit limit other services
    enforce when putting stock away.
    """
    chamber = _chamber_row(conn, chamber_code)
    if chamber["status"] == "decommissioned":
        raise StateError(
            f"chamber {chamber['code']} is decommissioned; locations cannot be added to it"
        )
    normalized = require_code(code, field="location code")
    clean_kind = require_choice(kind, LOCATION_KINDS, field="location kind")
    capacity = require_non_negative_int(capacity_units, field="capacity")
    address = _clean_address(aisle=aisle, rack=rack, level=level, position=position)
    existing = conn.execute("SELECT id FROM locations WHERE code = ?", (normalized,)).fetchone()
    if existing is not None:
        raise ConflictError(f"location code {normalized} already exists")
    with db_module.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO locations (chamber_id, code, aisle, rack, level, position, "
            "kind, capacity_units, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                int(chamber["id"]),
                normalized,
                address["aisle"],
                address["rack"],
                address["level"],
                address["position"],
                clean_kind,
                capacity,
                now_ts(),
            ),
        )
        _audit(
            conn,
            actor,
            "create",
            int(cursor.lastrowid or 0),
            {"code": normalized, "chamber": str(chamber["code"]), "kind": clean_kind},
        )
    return get_location(conn, normalized)


def _clean_address(*, aisle: str, rack: str, level: str, position: str) -> dict[str, str]:
    # Address parts are stored upper-cased so walk-order sorting and
    # handheld entry agree regardless of how they were typed.
    return {
        "aisle": optional_text(aisle, field="aisle", max_length=16).upper(),
        "rack": optional_text(rack, field="rack", max_length=16).upper(),
        "level": optional_text(level, field="level", max_length=16).upper(),
        "position": optional_text(position, field="position", max_length=16).upper(),
    }


def occupancy(
    conn: sqlite3.Connection,
    *,
    code: str | None = None,
    chamber_code: str | None = None,
) -> list[dict[str, Any]]:
    """Occupancy rows for one location, one chamber, or the whole site."""
    if code is not None:
        return [get_location(conn, code)]
    return list_locations(conn, chamber_code=chamber_code, limit=MAX_BULK_LOCATIONS)


# Bulk creation and availability live in ``locations_bulk`` and
# updates in ``locations_update`` (split for size); re-exported here
# so callers see one locations module.
from frostline.locations_bulk import bulk_create_locations as bulk_create_locations  # noqa: E402, PLC0414
from frostline.locations_bulk import find_available as find_available  # noqa: E402, PLC0414
from frostline.locations_update import update_location as update_location  # noqa: E402, PLC0414
