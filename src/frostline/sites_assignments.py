"""Chamber-to-site assignment.

Split from :mod:`frostline.sites` at the assignment seam: a chamber
optionally belongs to a site, and this module owns moving it between
sites (or unassigning it) while ``sites`` keeps the site registry
itself. ``sites`` re-exports :func:`assign_chamber` so it stays the
one import surface for the domain.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import NotFoundError, StateError
from frostline.sites_common import audit_site, require_site
from frostline.validation import require_code


def assign_chamber(
    conn: sqlite3.Connection,
    chamber_code: str,
    site_code: str | None,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Assign a chamber to a site, or unassign it with ``site_code=None``.

    Reassignment is allowed; assigning into a closed site is not.
    Open transfers keep their site pair and re-check locations at
    dispatch/arrival, so moving a chamber mid-transfer refuses
    clearly instead of silently misdelivering.
    """
    clean_chamber = require_code(chamber_code, field="chamber code")
    with db_module.transaction(conn):
        chamber = conn.execute("SELECT * FROM chambers WHERE code = ?", (clean_chamber,)).fetchone()
        if chamber is None:
            raise NotFoundError("chamber", clean_chamber)
        site_id: int | None = None
        site_label = ""
        if site_code is not None:
            site = require_site(conn, site_code)
            if site["status"] == "closed":
                raise StateError(f"site {site['code']} is closed and cannot take chambers")
            site_id = int(site["id"])
            site_label = str(site["code"])
        conn.execute("UPDATE chambers SET site_id = ? WHERE id = ?", (site_id, chamber["id"]))
        audit_site(
            conn,
            actor,
            "chamber.assign_site",
            int(chamber["id"]),
            {"chamber_code": clean_chamber, "site_code": site_label},
            entity="chamber",
        )
    return {
        "chamber_code": clean_chamber,
        "chamber_name": chamber["name"],
        "kind": chamber["kind"],
        "status": chamber["status"],
        "site_code": site_label,
    }
