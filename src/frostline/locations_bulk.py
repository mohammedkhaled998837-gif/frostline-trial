"""Bulk location creation and availability search (split)."""

from __future__ import annotations

import re
import sqlite3
import string
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.locations import (
    _ORDER,
    _SELECT,
    LOCATION_KINDS,
    MAX_BULK_LOCATIONS,
    _chamber_row,
    _enrich,
    get_location,
)
from frostline.timeutil import now_ts
from frostline.validation import (
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
)

_audit = audit.entity_recorder("location", "location")


def bulk_create_locations(
    conn: sqlite3.Connection,
    *,
    chamber_code: str,
    aisle: str,
    rack_from: int,
    rack_to: int,
    level_from: int,
    level_to: int,
    position_from: int = 1,
    position_to: int = 1,
    kind: str = "pallet",
    capacity_units: int = 0,
    code_pattern: str = "{aisle}-{rack:02d}-{level}",
    actor: str | None = None,
) -> list[dict[str, Any]]:
    """Lay out a rack range in one all-or-nothing operation.

    Codes come from ``code_pattern``, a format string over ``{aisle}``,
    ``{rack}``, ``{level}``, and ``{position}`` (format specs such as
    ``{rack:02d}`` work). The default names aisle A, rack 1, level 2 as
    ``A-01-2``; when positions vary, pass a pattern that includes
    ``{position}``. If any generated code already exists — or the
    pattern would generate the same code twice — nothing is created.
    """
    chamber = _chamber_row(conn, chamber_code)
    if chamber["status"] == "decommissioned":
        raise StateError(
            f"chamber {chamber['code']} is decommissioned; locations cannot be added to it"
        )
    clean_aisle = require_code(aisle, field="aisle")
    clean_kind = require_choice(kind, LOCATION_KINDS, field="location kind")
    capacity = require_non_negative_int(capacity_units, field="capacity")
    _validate_code_pattern(code_pattern)
    racks = _checked_range(rack_from, rack_to, field="rack")
    levels = _checked_range(level_from, level_to, field="level")
    positions = _checked_range(position_from, position_to, field="position")
    total = len(racks) * len(levels) * len(positions)
    if total > MAX_BULK_LOCATIONS:
        raise ValidationError(
            f"bulk create would make {total} locations; the limit is "
            f"{MAX_BULK_LOCATIONS} per operation — split the range"
        )
    planned: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for rack in racks:
        for level in levels:
            for position in positions:
                try:
                    raw_code = code_pattern.format(
                        aisle=clean_aisle, rack=rack, level=level, position=position
                    )
                except (KeyError, IndexError, ValueError, AttributeError, TypeError) as exc:
                    raise ValidationError(
                        f"code pattern {code_pattern!r} is invalid: {exc}. Use "
                        "{aisle}, {rack}, {level}, and {position} placeholders"
                    ) from None
                location_code = require_code(raw_code, field="generated location code")
                if location_code in seen:
                    raise ValidationError(
                        f"code pattern {code_pattern!r} generates {location_code} more "
                        "than once; include every varying part (rack, level, position) "
                        "in the pattern"
                    )
                seen.add(location_code)
                planned.append((location_code, f"{rack:02d}", str(level), str(position)))
    placeholders = ", ".join("?" for _ in planned)
    clashes = [
        str(row["code"])
        for row in conn.execute(
            f"SELECT code FROM locations WHERE code IN ({placeholders}) ORDER BY code",  # noqa: S608
            [entry[0] for entry in planned],
        )
    ]
    if clashes:
        shown = ", ".join(clashes[:5])
        extra = f" and {len(clashes) - 5} more" if len(clashes) > 5 else ""
        raise ConflictError(
            f"bulk create aborted, nothing was created: location codes already "
            f"exist: {shown}{extra}"
        )
    created_at = now_ts()
    with db_module.transaction(conn):
        conn.executemany(
            "INSERT INTO locations (chamber_id, code, aisle, rack, level, position, "
            "kind, capacity_units, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            [
                (
                    int(chamber["id"]),
                    location_code,
                    clean_aisle,
                    rack,
                    level,
                    position,
                    clean_kind,
                    capacity,
                    created_at,
                )
                for location_code, rack, level, position in planned
            ],
        )
        _audit(
            conn,
            actor,
            "bulk_create",
            str(chamber["code"]),
            {
                "chamber": str(chamber["code"]),
                "aisle": clean_aisle,
                "count": len(planned),
                "first_code": planned[0][0],
                "last_code": planned[-1][0],
            },
        )
    return [get_location(conn, entry[0]) for entry in planned]


def _checked_range(start: int, end: int, *, field: str) -> list[int]:
    require_positive_int(start, field=f"{field} from")
    require_positive_int(end, field=f"{field} to")
    if end < start:
        raise ValidationError(f"{field} range {start}-{end} ends before it starts")
    if end - start + 1 > MAX_BULK_LOCATIONS:
        # Reject before materializing: a typo'd range must not try to
        # build a billion-element list on its way to the size check.
        raise ValidationError(
            f"{field} range {start}-{end} alone exceeds the "
            f"{MAX_BULK_LOCATIONS} locations per bulk operation limit"
        )
    return list(range(start, end + 1))


def _validate_code_pattern(code_pattern: str) -> None:
    """Reject hostile format patterns before any code is generated.

    Only the four documented placeholders are allowed, with no
    attribute or index access (``{aisle.foo}``) and no giant field
    widths (``{rack:999999999d}`` would allocate a huge string before
    the code-length check ever ran).
    """
    allowed = {"aisle", "rack", "level", "position"}
    try:
        parsed = list(string.Formatter().parse(code_pattern))
    except ValueError as exc:
        raise ValidationError(f"code pattern {code_pattern!r} is invalid: {exc}") from None
    for _literal, field_name, format_spec, _conversion in parsed:
        if field_name is None:
            continue
        if field_name not in allowed:
            raise ValidationError(
                f"code pattern {code_pattern!r} uses unknown placeholder "
                f"{{{field_name}}}. Use {{aisle}}, {{rack}}, {{level}}, "
                "and {position} placeholders"
            )
        spec = format_spec or ""
        if "{" in spec or "}" in spec:
            raise ValidationError(
                f"code pattern {code_pattern!r} nests placeholders in a format spec"
            )
        for width in re.findall(r"\d+", spec):
            if int(width) > 64:
                raise ValidationError(
                    f"code pattern {code_pattern!r} has an implausible field "
                    f"width {width}; location codes are at most 64 characters"
                )


def find_available(
    conn: sqlite3.Connection,
    *,
    chamber_code: str,
    units: int,
    kind: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Active locations in a chamber that can take ``units`` more.

    Uncapacitated slots always qualify. Results are in walk order so
    putaway suggestions follow the route a forklift would drive.
    """
    chamber = _chamber_row(conn, chamber_code)
    needed = require_positive_int(units, field="units")
    clauses = ["l.chamber_id = ?", "l.status = 'active'"]
    params: list[object] = [int(chamber["id"])]
    if kind is not None:
        clauses.append("l.kind = ?")
        params.append(require_choice(kind, LOCATION_KINDS, field="location kind"))
    clauses.append("(l.capacity_units = 0 OR l.capacity_units - COALESCE(s.units_stored, 0) >= ?)")
    params.append(needed)
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        f"{_SELECT} WHERE {' AND '.join(clauses)} {_ORDER} LIMIT ?",
        params,
    )
    return [_enrich(row) for row in rows]
