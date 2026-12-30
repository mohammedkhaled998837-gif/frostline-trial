"""Downtime logging for the maintenance unit.

Split from :mod:`frostline.maintenance_work`, which re-exports these
names. Downtime is logged against a chamber and/or asset, optionally
linked to a work order whose equipment and chamber it inherits when
they are not named explicitly.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.maintenance import _audit_downtime, _linked_id, chamber_id_for, equipment_row
from frostline.maintenance_schema import require_maintenance_schema
from frostline.render import row_to_dict
from frostline.timeutil import now_ts, parse_ts, require_not_future
from frostline.validation import require_code, require_positive_int, require_text

Connection = sqlite3.Connection
Record = dict[str, Any]

DOWNTIME_SELECT = (
    "SELECT d.*, e.code AS equipment_code, c.code AS chamber_code, w.number AS work_order_number "
    "FROM maintenance_downtime d LEFT JOIN maintenance_equipment e ON e.id = d.equipment_id "
    "LEFT JOIN chambers c ON c.id = d.chamber_id "
    "LEFT JOIN maintenance_work_orders w ON w.id = d.work_order_id "
)


def downtime_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    started = parse_ts(str(row["started_at"]))
    end = parse_ts(str(row["ended_at"])) if row["ended_at"] else parse_ts(now_ts())
    record["minutes"] = max(0, int((end - started).total_seconds()) // 60)
    record["open"] = not row["ended_at"]
    return record


def _work_order(conn: Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="work order number")
    row = conn.execute(
        "SELECT w.*, e.code AS equipment_code FROM maintenance_work_orders w "
        "LEFT JOIN maintenance_equipment e ON e.id = w.equipment_id WHERE w.number = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        raise NotFoundError("work order", normalized)
    return row  # type: ignore[no-any-return]


def log_downtime(
    conn: Connection,
    *,
    reason: str,
    equipment_code: str | None = None,
    chamber_code: str | None = None,
    work_order_number: str | None = None,
    started_at: str | None = None,
    ended_at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Log downtime against a chamber and/or asset; no end = ongoing."""
    require_maintenance_schema(conn)
    clean_reason = require_text(reason, field="downtime reason", max_length=500)
    started = require_not_future(started_at, field="started at") if started_at else now_ts()
    ended = require_not_future(ended_at, field="ended at") if ended_at else ""
    if ended and ended < started:
        raise ValidationError("ended at must not be before the start time")
    with db_module.transaction(conn):
        work = _work_order(conn, work_order_number) if work_order_number else None
        equipment = equipment_row(conn, equipment_code) if equipment_code else None
        if equipment is None and work is not None and work["equipment_id"] is not None:
            equipment = equipment_row(conn, str(work["equipment_code"]))
        if (
            work is not None
            and equipment is not None
            and work["equipment_id"] is not None
            and int(work["equipment_id"]) != int(equipment["id"])
        ):
            raise ValidationError(
                f"work order {work['number']} is for equipment "
                f"{work['equipment_code']}, not {equipment['code']}"
            )
        chamber_id = chamber_id_for(conn, chamber_code)
        if chamber_id is None and work is not None and work["chamber_id"] is not None:
            chamber_id = int(work["chamber_id"])
        if chamber_id is None and equipment is not None and equipment["chamber_id"] is not None:
            chamber_id = int(equipment["chamber_id"])
        if equipment is None and chamber_id is None:
            raise ValidationError("downtime needs an equipment code, a chamber code, or both")
        cursor = conn.execute(
            "INSERT INTO maintenance_downtime (equipment_id, chamber_id, work_order_id, "
            "started_at, ended_at, reason, reported_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(equipment["id"]) if equipment is not None else None,
                chamber_id,
                int(work["id"]) if work is not None else None,
                started,
                ended,
                clean_reason,
                actor or "operator",
                now_ts(),
            ),
        )
        downtime_id = int(cursor.lastrowid or 0)
        _audit_downtime(conn, actor, "log", downtime_id, {"reason": clean_reason})
    row = conn.execute(DOWNTIME_SELECT + "WHERE d.id = ?", (downtime_id,)).fetchone()
    return downtime_dict(row)


def end_downtime(
    conn: Connection, downtime_id: int, *, ended_at: str | None = None, actor: str | None = None
) -> Record:
    require_maintenance_schema(conn)
    clean_id = require_positive_int(downtime_id, field="downtime id")
    ended = require_not_future(ended_at, field="ended at") if ended_at else now_ts()
    with db_module.transaction(conn):
        row = conn.execute(DOWNTIME_SELECT + "WHERE d.id = ?", (clean_id,)).fetchone()
        if row is None:
            raise NotFoundError("downtime", clean_id)
        if row["ended_at"]:
            raise StateError(f"downtime {clean_id} already ended at {row['ended_at']}")
        if ended < str(row["started_at"]):
            raise ValidationError("ended at must not be before the start time")
        conn.execute("UPDATE maintenance_downtime SET ended_at = ? WHERE id = ?", (ended, clean_id))
        _audit_downtime(conn, actor, "end", clean_id, {"ended_at": ended})
    updated = conn.execute(DOWNTIME_SELECT + "WHERE d.id = ?", (clean_id,)).fetchone()
    return downtime_dict(updated)


def list_downtime(
    conn: Connection,
    *,
    chamber_code: str | None = None,
    equipment_code: str | None = None,
    open_only: bool = False,
    limit: int = 100,
) -> list[Record]:
    require_maintenance_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if chamber_code is not None:
        clauses.append("d.chamber_id = ?")
        params.append(_linked_id(conn, chamber_code, "chambers", "chamber", None))
    if equipment_code is not None:
        clauses.append("d.equipment_id = ?")
        params.append(int(equipment_row(conn, equipment_code)["id"]))
    if open_only:
        clauses.append("d.ended_at = ''")
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = conn.execute(
        DOWNTIME_SELECT + where + "ORDER BY d.started_at DESC, d.id DESC LIMIT ?",
        [*params, require_positive_int(limit, field="limit")],
    ).fetchall()
    return [downtime_dict(row) for row in rows]
