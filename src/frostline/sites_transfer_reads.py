"""Transfer read views: lookups, listings, in-transit report.

Split from :mod:`frostline.sites_reports`; writing transfers lives
in :mod:`frostline.sites_transfers`. Everything here is read-only.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.sites_common import require_site, site_row_by_id
from frostline.validation import (
    require_choice,
    require_non_negative_int,
    require_positive_int,
    require_text,
    where_clause,
)

TRANSFER_STATUSES = ("draft", "dispatched", "partially_received", "received", "cancelled")


def transfer_remaining(line: sqlite3.Row) -> int:
    """Units of a line still in transit (dispatched, unaccounted)."""
    return (
        int(line["qty_dispatched"])
        - int(line["qty_received"])
        - int(line["qty_damaged"])
        - int(line["qty_short"])
    )


def transfer_lines(conn: sqlite3.Connection, transfer_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM site_transfer_lines WHERE transfer_id = ? ORDER BY id", (transfer_id,)
        )
    )


def require_transfer(conn: sqlite3.Connection, reference: str) -> sqlite3.Row:
    clean = require_text(reference, field="transfer reference", max_length=64)
    row = conn.execute(
        "SELECT * FROM site_transfers WHERE UPPER(reference) = ?", (clean.upper(),)
    ).fetchone()
    if row is None:
        raise NotFoundError("site transfer", clean)
    return row  # type: ignore[no-any-return]


def transfer_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    record = row_to_dict(row)
    record["from_site_code"] = site_row_by_id(conn, int(row["from_site_id"]))["code"]
    record["to_site_code"] = site_row_by_id(conn, int(row["to_site_id"]))["code"]
    lines = []
    for line in conn.execute(
        "SELECT tl.*, lots.lot_code, p.sku, c.code AS customer_code, "
        "fl.code AS from_location_code, dl.code AS to_location_code "
        "FROM site_transfer_lines tl JOIN lots ON lots.id = tl.lot_id "
        "JOIN products p ON p.id = lots.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN locations fl ON fl.id = tl.from_location_id "
        "JOIN locations dl ON dl.id = tl.to_location_id "
        "WHERE tl.transfer_id = ? ORDER BY tl.id",
        (row["id"],),
    ):
        entry = row_to_dict(line)
        entry["in_transit_units"] = transfer_remaining(line)
        lines.append(entry)
    record["lines"] = lines
    for field in ("planned", "dispatched", "received", "damaged", "short"):
        record[f"total_{field}_units"] = sum(int(line[f"qty_{field}"]) for line in lines)
    record["total_in_transit_units"] = sum(line["in_transit_units"] for line in lines)
    return record


def get_transfer(conn: sqlite3.Connection, reference: str) -> dict[str, Any]:
    return transfer_dict(conn, require_transfer(conn, reference))


def list_transfers(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    from_site_code: str | None = None,
    to_site_code: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, TRANSFER_STATUSES, field="transfer status"))
    for code, column in ((from_site_code, "from_site_id"), (to_site_code, "to_site_id")):
        if code is not None:
            clauses.append(f"{column} = ?")
            params.append(int(require_site(conn, code)["id"]))
    where = where_clause(clauses)
    params.extend(
        [
            require_positive_int(limit, field="limit"),
            require_non_negative_int(offset, field="offset"),
        ]
    )
    rows = conn.execute(
        f"SELECT * FROM site_transfers {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
        params,
    ).fetchall()
    return [transfer_dict(conn, row) for row in rows]


def in_transit_report(
    conn: sqlite3.Connection, site_code: str | None = None
) -> list[dict[str, Any]]:
    """Units on the road right now, per transfer line."""
    clauses = ["t.status IN ('dispatched', 'partially_received')"]
    params: list[object] = []
    if site_code is not None:
        site_id = int(require_site(conn, site_code)["id"])
        clauses.append("(t.from_site_id = ? OR t.to_site_id = ?)")
        params.extend([site_id, site_id])
    rows = conn.execute(
        "SELECT t.reference, t.status, t.dispatched_at, fs.code AS from_site_code, "  # noqa: S608
        "ts.code AS to_site_code, c.code AS customer_code, p.sku, lots.lot_code, "
        "fl.code AS from_location_code, dl.code AS to_location_code, "
        "tl.qty_dispatched - tl.qty_received - tl.qty_damaged - tl.qty_short "
        "AS in_transit_units "
        "FROM site_transfer_lines tl JOIN site_transfers t ON t.id = tl.transfer_id "
        "JOIN sites fs ON fs.id = t.from_site_id JOIN sites ts ON ts.id = t.to_site_id "
        "JOIN lots ON lots.id = tl.lot_id JOIN products p ON p.id = lots.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN locations fl ON fl.id = tl.from_location_id "
        "JOIN locations dl ON dl.id = tl.to_location_id "
        f"WHERE {' AND '.join(clauses)} AND in_transit_units > 0 "
        "ORDER BY t.dispatched_at, t.reference, tl.id",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]
