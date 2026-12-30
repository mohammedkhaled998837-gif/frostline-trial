"""Planning and reading picking waves.

Split out of :mod:`frostline.waves` (which owns wave membership:
adding and removing orders) to keep both files focused. The public
functions are re-exported from ``waves``, so callers may import them
from either module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.errors import NotFoundError
from frostline.numbering import next_document_number
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import capped_limit, optional_text, require_choice, require_code
from frostline.waves_common import WAVE_STATUSES, _wave_dict, _wave_row, audit_wave, require_str
from frostline.waves_schema import require_waves_schema

__all__ = [
    "create_wave",
    "get_wave",
    "list_waves",
]


def get_wave(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One wave with its member orders and unit progress."""
    require_waves_schema(conn)
    return _wave_dict(conn, _wave_row(conn, number))


def list_waves(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    """Waves newest first, optionally filtered by status."""
    require_waves_schema(conn)
    clean_limit = capped_limit(limit)
    clauses = ""
    params: list[object] = []
    if status is not None:
        clauses = "WHERE w.status = ?"
        params.append(
            require_choice(
                require_str(status, field="wave status"), WAVE_STATUSES, field="wave status"
            )
        )
    rows = conn.execute(
        "SELECT w.*, COUNT(wo.id) AS member_rows, "  # noqa: S608
        "SUM(CASE WHEN wo.status = 'done' THEN 1 ELSE 0 END) AS done_rows "
        f"FROM picking_waves w LEFT JOIN wave_orders wo ON wo.wave_id = w.id {clauses} "
        "GROUP BY w.id ORDER BY w.id DESC LIMIT ?",
        [*params, clean_limit],
    )
    return [row_to_dict(row) for row in rows]


def _next_number(conn: sqlite3.Connection) -> str:
    """Next ``WAVE-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="WAVE", table="picking_waves")


def create_wave(
    conn: sqlite3.Connection,
    *,
    zone: str | None = None,
    chamber_code: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Open a planned wave, optionally tagged for a zone or chamber.

    The zone/chamber tag is planning data: it records which part of
    the building the wave was planned for. A named chamber must
    exist, so a typo fails here instead of on the pick list.
    """
    require_waves_schema(conn)
    clean_zone = optional_text(
        require_str(zone, field="zone") if zone is not None else None,
        field="zone",
        max_length=60,
    )
    clean_chamber = ""
    if chamber_code:
        clean_chamber = require_code(
            require_str(chamber_code, field="chamber code"), field="chamber code"
        )
    clean_note = optional_text(
        require_str(note, field="note") if note is not None else None, field="note"
    )
    with db.transaction(conn):
        if clean_chamber:
            found = conn.execute(
                "SELECT id FROM chambers WHERE UPPER(code) = ?", (clean_chamber,)
            ).fetchone()
            if found is None:
                raise NotFoundError("chamber", clean_chamber)
        number = _next_number(conn)
        conn.execute(
            "INSERT INTO picking_waves (number, zone, chamber_code, note, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (number, clean_zone, clean_chamber, clean_note, now_ts()),
        )
        audit_wave(
            conn, actor, "create", number, {"zone": clean_zone, "chamber_code": clean_chamber}
        )
    return get_wave(conn, number)
