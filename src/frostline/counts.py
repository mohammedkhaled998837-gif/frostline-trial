"""Cycle counts: snapshot, count blind, apply variances.

A count freezes expectations, not the warehouse. Starting a count
snapshots the expected quantity of every lot stored at the location;
the counter then records what is physically there, including lots the
system did not expect (expected zero) and expected lots that are gone
(counted zero). Completing the count applies each variance as a
signed delta on top of whatever the stock row holds *now*, so a
legitimate movement made while counting is preserved rather than
overwritten by a stale snapshot.

One guard is absolute: a count may never push a stock row below its
reserved quantity. Reserved units are promised to an order; if the
shelf holds fewer than that, the reservation must be released or the
shelf recounted first. Completion is rejected as a whole in that
case — silently clamping the counted number would falsify the count.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.counts_lots import resolve_location, resolve_lot
from frostline.counts_reports import accuracy_stats, counts_due
from frostline.errors import ConflictError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_non_negative_int,
    require_positive_int,
    where_clause,
)

COUNT_STATUSES = ("open", "completed", "cancelled")

__all__ = [
    "COUNT_STATUSES",
    "accuracy_stats",
    "cancel_count",
    "complete_count",
    "counts_due",
    "get_count",
    "list_counts",
    "record_count_line",
    "start_count",
]

_audit = audit.entity_recorder("count", "count")


def _require_open(count: sqlite3.Row, action: str) -> None:
    if str(count["status"]) != "open":
        raise StateError(f"cannot {action} count {count['id']}: it is {count['status']}, not open")


def list_counts(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    location_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_positive_int(limit, field="limit")
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("counts.status = ?")
        params.append(require_choice(status, COUNT_STATUSES, field="status"))
    if location_code is not None:
        clauses.append("counts.location_id = ?")
        params.append(int(resolve_location(conn, location_code)["id"]))
    where = where_clause(clauses)
    params.append(limit)
    rows = conn.execute(
        "SELECT counts.*, locations.code AS location_code, "  # noqa: S608
        "COUNT(count_lines.id) AS line_count, "
        "SUM(CASE WHEN count_lines.counted_qty IS NOT NULL THEN 1 ELSE 0 END) "
        "AS counted_line_count "
        "FROM counts JOIN locations ON locations.id = counts.location_id "
        "LEFT JOIN count_lines ON count_lines.count_id = counts.id "
        f"{where} GROUP BY counts.id ORDER BY counts.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def start_count(
    conn: sqlite3.Connection,
    *,
    location_code: str,
    counted_by: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Open a count at a location and snapshot expected quantities."""
    location = resolve_location(conn, location_code)
    if str(location["status"]) == "decommissioned":
        raise StateError(f"location {location['code']} is decommissioned and cannot be counted")
    existing = conn.execute(
        "SELECT id FROM counts WHERE location_id = ? AND status = 'open'",
        (int(location["id"]),),
    ).fetchone()
    if existing is not None:
        raise ConflictError(
            f"location {location['code']} already has open count {existing['id']}; "
            "complete or cancel it before starting another"
        )
    with db.transaction(conn):
        cursor = conn.execute(
            "INSERT INTO counts (location_id, status, started_at, counted_by, note) "
            "VALUES (?, 'open', ?, ?, ?)",
            (
                int(location["id"]),
                now_ts(),
                actor_name(counted_by) if counted_by else actor_name(actor),
                optional_text(note, field="note"),
            ),
        )
        count_id = int(cursor.lastrowid or 0)
        snapshot = conn.execute(
            "SELECT lot_id, qty_units FROM stock "
            "WHERE location_id = ? AND qty_units > 0 ORDER BY lot_id",
            (int(location["id"]),),
        ).fetchall()
        for row in snapshot:
            conn.execute(
                "INSERT INTO count_lines (count_id, lot_id, expected_qty) VALUES (?, ?, ?)",
                (count_id, int(row["lot_id"]), int(row["qty_units"])),
            )
        _audit(
            conn,
            actor,
            "start",
            count_id,
            {"location": location["code"], "expected_lines": len(snapshot)},
        )
    return get_count(conn, count_id)


def record_count_line(
    conn: sqlite3.Connection,
    count_id: int,
    *,
    lot_reference: str | int,
    counted_qty: int,
    actor: str | None = None,
) -> dict[str, Any]:
    """Record (or re-record) the counted quantity for one lot.

    A lot that was not in the snapshot is added with expected zero:
    finding stock the system does not know about is exactly what cycle
    counts are for.
    """
    require_non_negative_int(counted_qty, field="counted_qty")
    count = _fetch_count(conn, count_id)
    _require_open(count, "record lines on")
    lot = resolve_lot(conn, lot_reference)
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO count_lines (count_id, lot_id, expected_qty, counted_qty) "
            "VALUES (?, ?, 0, ?) "
            "ON CONFLICT(count_id, lot_id) DO UPDATE SET counted_qty = excluded.counted_qty",
            (count_id, int(lot["id"]), counted_qty),
        )
        _audit(
            conn,
            actor,
            "record",
            count_id,
            {"lot_id": int(lot["id"]), "counted_qty": counted_qty},
        )
    return get_count(conn, count_id)


# Reading one count lives in counts_detail (split for size);
# re-exported here so callers see one counts module. It loads
# before counts_complete, which reads these helpers from here.
from frostline.counts_detail import _LINE_SELECT as _LINE_SELECT  # noqa: E402, I001, PLC0414
from frostline.counts_detail import _fetch_count as _fetch_count  # noqa: E402, PLC0414
from frostline.counts_detail import _line_dict as _line_dict  # noqa: E402, PLC0414
from frostline.counts_detail import _summary as _summary  # noqa: E402, PLC0414
from frostline.counts_detail import get_count as get_count  # noqa: E402, PLC0414

# Completion and cancellation live in counts_complete (split for
# size); re-exported here so callers see one counts module. The
# import sits at the bottom because counts_complete reads the shared
# helpers above from this module.
from frostline.counts_complete import cancel_count, complete_count  # noqa: E402
