"""Sites: the physical cold stores a warehouse network operates.

A site is a place — a code, a name, and the local timezone label its
paperwork is read in (timestamps stay UTC; the label is for humans).
Chambers optionally belong to a site, so a single-warehouse database
never has to create one. Status is ``active`` / ``inactive`` (a
pause: no new transfers, history readable) / ``closed`` (terminal,
refused while active chambers or open transfers remain). Writing
inter-site transfers lives in :mod:`frostline.sites_transfers`;
reporting (occupancy, stock, summaries, transfer read views) lives
in :mod:`frostline.sites_reports`; chamber assignment lives in
:mod:`frostline.sites_assignments`. All are re-exported here.
"""

from __future__ import annotations

import sqlite3
from functools import partial
from typing import TYPE_CHECKING, Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError
from frostline.sites_common import (
    OPEN_TRANSFER_STATUSES,
    SITE_STATUSES,
    audit_site,
    enrich_site,
    require_site,
    require_timezone,
    site_row_by_id,
)
from frostline.sites_reports import (
    TRANSFER_STATUSES,
    get_transfer,
    in_transit_report,
    list_transfers,
    require_transfer,
    site_occupancy,
    site_stock,
    site_summary,
    transfer_dict,
    transfer_lines,
    transfer_remaining,
)
from frostline.timeutil import now_ts
from frostline.validation import (
    ListKwargs,
    optional_text,
    registry_page,
    require_choice,
    require_code,
    require_text,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack

__all__ = [
    "OPEN_TRANSFER_STATUSES",
    "SITE_STATUSES",
    "TRANSFER_STATUSES",
    "assign_chamber",
    "create_site",
    "get_site",
    "get_transfer",
    "in_transit_report",
    "list_sites",
    "list_transfers",
    "require_site",
    "require_timezone",
    "require_transfer",
    "set_site_status",
    "site_occupancy",
    "site_row_by_id",
    "site_stock",
    "site_summary",
    "transfer_dict",
    "transfer_lines",
    "transfer_remaining",
    "update_site",
]


def get_site(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    return enrich_site(conn, require_site(conn, code))


def create_site(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    timezone: str = "UTC",
    city: str = "",
    country: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    normalized = require_code(code, field="site code")
    clean_name = require_text(name, field="site name")
    clean_tz = require_timezone(timezone)
    clean_city = optional_text(city, field="city", max_length=100)
    clean_country = optional_text(country, field="country", max_length=100)
    with db_module.transaction(conn):
        existing = conn.execute("SELECT id FROM sites WHERE code = ?", (normalized,)).fetchone()
        if existing is not None:
            raise ConflictError(f"site code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO sites (code, name, timezone, city, country, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?)",
            (normalized, clean_name, clean_tz, clean_city, clean_country, now_ts()),
        )
        audit_site(
            conn,
            actor,
            "site.create",
            int(cursor.lastrowid or 0),
            {"code": normalized, "name": clean_name, "timezone": clean_tz},
        )
    return get_site(conn, normalized)


def list_sites(conn: sqlite3.Connection, **kwargs: Unpack[ListKwargs]) -> list[dict[str, Any]]:
    return registry_page(
        conn,
        "sites",
        choices=SITE_STATUSES,
        field="site status",
        search_columns=("code", "name", "city"),
        present=partial(enrich_site, conn),
        default_limit=500,
        **kwargs,
    )


def update_site(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    timezone: str | None = None,
    city: str | None = None,
    country: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    updates: dict[str, str] = {}
    if name is not None:
        updates["name"] = require_text(name, field="site name")
    if timezone is not None:
        updates["timezone"] = require_timezone(timezone)
    if city is not None:
        updates["city"] = optional_text(city, field="city", max_length=100)
    if country is not None:
        updates["country"] = optional_text(country, field="country", max_length=100)
    if not updates:
        raise StateError("nothing to update: pass name, timezone, city, or country")
    assignments = ", ".join(f"{field} = ?" for field in updates)
    with db_module.transaction(conn):
        site = require_site(conn, code)
        if site["status"] == "closed":
            raise StateError(f"site {site['code']} is closed and cannot be edited")
        conn.execute(
            f"UPDATE sites SET {assignments} WHERE id = ?",  # noqa: S608
            [*updates.values(), site["id"]],
        )
        audit_site(conn, actor, "site.update", int(site["id"]), {"code": site["code"], **updates})
    return get_site(conn, str(site["code"]))


def set_site_status(
    conn: sqlite3.Connection,
    code: str,
    status: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Move a site between active/inactive, or close it for good.

    Closing is refused while active chambers are assigned, transfers
    are still open in either direction, or non-retired maintenance
    equipment is still linked to the site.
    """
    target = require_choice(status, SITE_STATUSES, field="site status")
    # Blocker checks inside the transaction: a chamber assigned (or a
    # transfer opened) concurrently must not slip past a close.
    with db_module.transaction(conn):
        site = require_site(conn, code)
        current = str(site["status"])
        if current == "closed":
            raise StateError(f"site {site['code']} is closed; closed sites cannot reopen")
        if target == current:
            raise StateError(f"site {site['code']} is already {current}")
        if target == "closed":
            placeholders = ", ".join("?" for _ in OPEN_TRANSFER_STATUSES)
            blockers = conn.execute(
                "SELECT (SELECT COUNT(*) FROM chambers WHERE site_id = ? "  # noqa: S608
                "AND status = 'active') AS chambers, "
                "(SELECT COUNT(*) FROM site_transfers WHERE (from_site_id = ? "
                f"OR to_site_id = ?) AND status IN ({placeholders})) AS transfers",
                [site["id"], site["id"], site["id"], *OPEN_TRANSFER_STATUSES],
            ).fetchone()
            if int(blockers["chambers"]) > 0:
                raise StateError(
                    f"site {site['code']} still has {int(blockers['chambers'])} active "
                    "chamber(s); decommission or unassign them before closing"
                )
            if int(blockers["transfers"]) > 0:
                raise StateError(
                    f"site {site['code']} has {int(blockers['transfers'])} open "
                    "transfer(s); receive or cancel them before closing"
                )
            equipment = conn.execute(
                "SELECT COUNT(*) AS n FROM maintenance_equipment "
                "WHERE site_id = ? AND status != 'retired'",
                (site["id"],),
            ).fetchone()
            if equipment is not None and int(equipment["n"]) > 0:
                raise StateError(
                    f"site {site['code']} still has {int(equipment['n'])} non-retired "
                    "equipment item(s); retire them before closing"
                )
        conn.execute("UPDATE sites SET status = ? WHERE id = ?", (target, site["id"]))
        audit_site(
            conn,
            actor,
            "site.status",
            int(site["id"]),
            {"code": site["code"], "from": current, "to": target},
        )
    return get_site(conn, str(site["code"]))


# Chamber assignment lives in a sibling module; re-exported here so
# ``sites`` is the one import surface. It imports only from
# ``sites_common``, so this bottom import cannot cycle back.
from frostline.sites_assignments import assign_chamber  # noqa: E402
