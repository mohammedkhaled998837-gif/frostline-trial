"""Permit record assembly: child rows and the joined permit dict.

The workflow and report modules render a permit the same way --
the joined row plus its hazards, controls, isolations, and events
-- and fetch child rows scoped to their permit; those mechanics
live here, shared through :mod:`frostline.permits_common`.
"""

from __future__ import annotations

import sqlite3

from frostline.chambers_common import Record
from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.validation import require_positive_int

_CHILD_TABLES = {
    "hazard": "permit_hazards",
    "control": "permit_controls",
    "isolation": "permit_isolations",
}


def _children(conn: sqlite3.Connection, table: str, permit_id: int) -> list[Record]:
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE permit_id = ? ORDER BY id",  # noqa: S608
        (permit_id,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def _permit_dict(conn: sqlite3.Connection, row: sqlite3.Row, *, children: bool = False) -> Record:
    record = row_to_dict(row)
    if children:
        permit_id = int(row["id"])
        record["hazards"] = _children(conn, "permit_hazards", permit_id)
        record["controls"] = _children(conn, "permit_controls", permit_id)
        record["isolations"] = _children(conn, "permit_isolations", permit_id)
        record["events"] = _children(conn, "permit_events", permit_id)
    return record


def _child_row(
    conn: sqlite3.Connection, kind: str, permit: sqlite3.Row, child_id: int
) -> sqlite3.Row:
    require_positive_int(child_id, field=f"{kind} id")
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM {_CHILD_TABLES[kind]} WHERE id = ? AND permit_id = ?",  # noqa: S608
        (child_id, permit["id"]),
    ).fetchone()
    if row is None:
        raise NotFoundError(kind, child_id)
    return row


def _unrestored_points(conn: sqlite3.Connection, permit_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM permit_isolations WHERE permit_id = ? "
        "AND isolated_at <> '' AND restored_at = '' ORDER BY id",
        (permit_id,),
    ).fetchall()
