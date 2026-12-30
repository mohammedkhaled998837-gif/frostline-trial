"""Site reporting: occupancy, stock, and summaries.

Writing transfers lives in :mod:`frostline.sites_transfers` and
reading them in :mod:`frostline.sites_transfer_reads` (re-exported
below). Everything is read-only.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.render import row_to_dict
from frostline.sites_common import OPEN_TRANSFER_STATUSES, enrich_site, require_site
from frostline.validation import require_code, require_positive_int


def _occupancy_row(conn: sqlite3.Connection, site_id: int | None, site_code: str) -> dict[str, Any]:
    """Capacity and stock totals for one site (or unassigned chambers)."""
    site_filter = "ch.site_id IS NULL" if site_id is None else "ch.site_id = ?"
    params: list[object] = [] if site_id is None else [site_id]
    row = conn.execute(
        "SELECT COUNT(DISTINCT ch.id) AS chambers, COUNT(DISTINCT l.id) AS locations, "  # noqa: S608
        "COALESCE(SUM(l.capacity_units), 0) AS capacity_units "
        "FROM chambers ch LEFT JOIN locations l ON l.chamber_id = ch.id "
        f"WHERE {site_filter}",
        params,
    ).fetchone()
    stock = conn.execute(
        "SELECT COALESCE(SUM(s.qty_units), 0) AS units, "  # noqa: S608
        "COALESCE(SUM(s.reserved_units), 0) AS reserved, "
        "COUNT(DISTINCT s.lot_id) AS lots "
        "FROM stock s JOIN locations l ON l.id = s.location_id "
        f"JOIN chambers ch ON ch.id = l.chamber_id WHERE {site_filter} AND s.qty_units > 0",
        params,
    ).fetchone()
    capacity = int(row["capacity_units"])
    units = int(stock["units"])
    # Capacity 0 locations are unmetered, so a percentage would be
    # invented precision; report None instead.
    return {
        "site_code": site_code,
        "chambers": int(row["chambers"]),
        "locations": int(row["locations"]),
        "capacity_units": capacity,
        "occupied_units": units,
        "reserved_units": int(stock["reserved"]),
        "available_units": units - int(stock["reserved"]),
        "free_units": max(capacity - units, 0) if capacity > 0 else None,
        "occupancy_percent": round(100.0 * units / capacity, 1) if capacity > 0 else None,
        "lots_on_hand": int(stock["lots"]),
    }


def site_occupancy(conn: sqlite3.Connection, site_code: str | None = None) -> list[dict[str, Any]]:
    """Occupancy per site; unassigned chambers get their own row."""
    if site_code is not None:
        site = require_site(conn, site_code)
        return [_occupancy_row(conn, int(site["id"]), str(site["code"]))]
    rows = [
        _occupancy_row(conn, int(site["id"]), str(site["code"]))
        for site in conn.execute("SELECT id, code FROM sites ORDER BY code")
    ]
    unassigned = _occupancy_row(conn, None, "")
    if unassigned["chambers"] > 0:
        unassigned["site_code"] = "(unassigned)"
        rows.append(unassigned)
    return rows


def site_stock(
    conn: sqlite3.Connection,
    site_code: str,
    *,
    customer_code: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """On-hand stock at a site, one row per lot position."""
    site = require_site(conn, site_code)
    clauses = ["ch.site_id = ?", "s.qty_units > 0"]
    params: list[object] = [site["id"]]
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        "SELECT c.code AS customer_code, p.sku, p.name AS product_name, "  # noqa: S608
        "lots.lot_code, lots.expiry_date, lots.status AS lot_status, "
        "ch.code AS chamber_code, l.code AS location_code, "
        "s.qty_units, s.reserved_units, s.qty_units - s.reserved_units AS available_units "
        "FROM stock s JOIN locations l ON l.id = s.location_id "
        "JOIN chambers ch ON ch.id = l.chamber_id JOIN lots ON lots.id = s.lot_id "
        "JOIN products p ON p.id = lots.product_id JOIN customers c ON c.id = p.customer_id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY c.code, p.sku, lots.expiry_date = '', lots.expiry_date, l.code "
        "LIMIT ?",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def site_summary(conn: sqlite3.Connection, site_code: str) -> dict[str, Any]:
    """One-screen health of a site: stock, excursions, transfers."""
    site = require_site(conn, site_code)
    summary = enrich_site(conn, site)
    summary.update(_occupancy_row(conn, int(site["id"]), str(site["code"])))
    excursions = conn.execute(
        "SELECT COALESCE(SUM(e.status = 'open'), 0) AS open_count, "
        "COALESCE(SUM(e.status = 'acknowledged'), 0) AS acknowledged_count, "
        "COALESCE(SUM(e.status != 'resolved' AND e.severity = 'critical'), 0) "
        "AS critical_unresolved "
        "FROM excursions e JOIN chambers ch ON ch.id = e.chamber_id "
        "WHERE ch.site_id = ?",
        (site["id"],),
    ).fetchone()
    summary["open_excursions"] = int(excursions["open_count"])
    summary["acknowledged_excursions"] = int(excursions["acknowledged_count"])
    summary["critical_unresolved_excursions"] = int(excursions["critical_unresolved"])
    placeholders = ", ".join("?" for _ in OPEN_TRANSFER_STATUSES)
    for label, column in (("outbound", "from_site_id"), ("inbound", "to_site_id")):
        row = conn.execute(
            f"SELECT COUNT(DISTINCT t.id) AS transfers, "  # noqa: S608
            "COALESCE(SUM(tl.qty_dispatched - tl.qty_received "
            "- tl.qty_damaged - tl.qty_short), 0) AS in_transit_units "
            "FROM site_transfers t "
            "LEFT JOIN site_transfer_lines tl ON tl.transfer_id = t.id "
            f"WHERE t.{column} = ? AND t.status IN ({placeholders})",
            [site["id"], *OPEN_TRANSFER_STATUSES],
        ).fetchone()
        summary[f"open_{label}_transfers"] = int(row["transfers"])
        summary[f"in_transit_{label}_units"] = int(row["in_transit_units"])
    return summary


# Transfer read views live in ``sites_transfer_reads`` (split for
# size); re-exported here so existing imports keep working.
from frostline.sites_transfer_reads import TRANSFER_STATUSES as TRANSFER_STATUSES  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import get_transfer as get_transfer  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import in_transit_report as in_transit_report  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import list_transfers as list_transfers  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import require_transfer as require_transfer  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import transfer_dict as transfer_dict  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import transfer_lines as transfer_lines  # noqa: E402, PLC0414
from frostline.sites_transfer_reads import transfer_remaining as transfer_remaining  # noqa: E402, PLC0414
