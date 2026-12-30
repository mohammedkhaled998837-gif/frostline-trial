"""Chamber creation and listing.

Split from ``chambers`` (chamber updates and the decommission
guard), which re-exports :func:`create_chamber`,
:func:`get_chamber`, and :func:`list_chambers` so existing
callers are unchanged.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import (
    CHAMBER_KINDS,
    CHAMBER_STATUSES,
    Record,
    chamber_dict,
    chamber_row,
    validate_band,
    validate_grading,
)
from frostline.errors import ConflictError
from frostline.timeutil import now_ts
from frostline.validation import (
    choice_clause,
    presented_page,
    require_choice,
    require_code,
    require_text,
)

__all__ = [
    "create_chamber",
    "get_chamber",
    "list_chambers",
]

_audit = audit.entity_recorder("chamber", "chamber")


def create_chamber(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    kind: str,
    temp_min_milli: int,
    temp_max_milli: int,
    target_milli: int,
    severity_minor_limit_milli: int | None = None,
    severity_major_limit_milli: int | None = None,
    severity_sustained_minutes: int | None = None,
    actor: str | None = None,
) -> Record:
    """Create a chamber with its permitted temperature band.

    Excursion grading thresholds are the operator's own policy for
    this chamber: state all three, or none and excursions stay
    ungraded until they are stated. No built-in limits are applied.
    """
    normalized = require_code(code, field="chamber code")
    clean_name = require_text(name, field="chamber name")
    clean_kind = require_choice(kind, CHAMBER_KINDS, field="chamber kind")
    validate_band(temp_min_milli, temp_max_milli, target_milli)
    grading = validate_grading(
        severity_minor_limit_milli, severity_major_limit_milli, severity_sustained_minutes
    )
    with db_module.transaction(conn):
        existing = conn.execute("SELECT id FROM chambers WHERE code = ?", (normalized,)).fetchone()
        if existing is not None:
            raise ConflictError(f"chamber code already exists: {normalized}")
        cursor = conn.execute(
            "INSERT INTO chambers (code, name, kind, temp_min_milli, temp_max_milli, "
            "target_milli, severity_minor_limit_milli, severity_major_limit_milli, "
            "severity_sustained_minutes, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                normalized,
                clean_name,
                clean_kind,
                temp_min_milli,
                temp_max_milli,
                target_milli,
                grading[0] if grading else None,
                grading[1] if grading else None,
                grading[2] if grading else None,
                now_ts(),
            ),
        )
        chamber_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "create",
            normalized,
            {
                "kind": clean_kind,
                "name": clean_name,
                "severity_grading": list(grading) if grading else None,
            },
        )
    return get_chamber(conn, normalized) | {"id": chamber_id}


def get_chamber(conn: sqlite3.Connection, code: str) -> Record:
    return chamber_dict(chamber_row(conn, code))


def list_chambers(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Record]:
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "kind", kind, CHAMBER_KINDS, field="chamber kind")
    choice_clause(clauses, params, "status", status, CHAMBER_STATUSES, field="chamber status")
    return presented_page(
        conn,
        "SELECT * FROM chambers",
        clauses,
        params,
        order_by="code",
        limit=limit,
        offset=offset,
        present=chamber_dict,
    )
