"""Location updates: capacity, address, and status changes.

Split from :mod:`frostline.locations` (which owns the location
registry and re-exports ``update_location``) so each module stays
reviewable. Code, chamber, and kind are identity and never change;
see ``update_location`` for the stock and capacity guards.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import StateError
from frostline.locations import LOCATION_STATUSES, _audit, _clean_address, get_location
from frostline.validation import require_choice, require_non_negative_int


def update_location(
    conn: sqlite3.Connection,
    code: str,
    *,
    capacity_units: int | None = None,
    status: str | None = None,
    aisle: str | None = None,
    rack: str | None = None,
    level: str | None = None,
    position: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Update a location's capacity, address, or status.

    Code, chamber, and kind are identity and never change. A location
    holding stock cannot be blocked or decommissioned — the stock must
    be moved out first — and capacity cannot shrink below what is
    already stored (setting it to zero lifts the limit entirely).
    """
    current = get_location(conn, code)
    changes: dict[str, object] = {}
    if capacity_units is not None:
        capacity = require_non_negative_int(capacity_units, field="capacity")
        stored = int(current["units_stored"])
        if 0 < capacity < stored:
            raise StateError(
                f"location {current['code']} holds {stored} units; "
                f"capacity cannot shrink to {capacity}"
            )
        changes["capacity_units"] = capacity
    if status is not None:
        new_status = require_choice(status, LOCATION_STATUSES, field="location status")
        if new_status != current["status"]:
            if new_status in ("blocked", "decommissioned") and int(current["units_stored"]) > 0:
                raise StateError(
                    f"location {current['code']} holds {current['units_stored']} units; "
                    f"move the stock out before marking it {new_status}"
                )
            changes["status"] = new_status
    address = _clean_address(
        aisle=current["aisle"] if aisle is None else aisle,
        rack=current["rack"] if rack is None else rack,
        level=current["level"] if level is None else level,
        position=current["position"] if position is None else position,
    )
    changes.update(
        {field_name: value for field_name, value in address.items() if value != current[field_name]}
    )
    if not changes:
        return current
    assignments = ", ".join(f"{name} = ?" for name in changes)
    with db_module.transaction(conn):
        conn.execute(
            f"UPDATE locations SET {assignments} WHERE id = ?",  # noqa: S608
            [*changes.values(), int(current["id"])],
        )
        _audit(
            conn,
            actor,
            "update",
            int(current["id"]),
            {"code": str(current["code"]), "changes": changes},
        )
    return get_location(conn, str(current["code"]))
