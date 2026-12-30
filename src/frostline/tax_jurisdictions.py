"""Tax jurisdictions: the registry rules and profiles point at.

The jurisdiction half of :mod:`frostline.tax`: registering a
jurisdiction under a unique operator code, listing and reading
jurisdictions with their active-rule and customer counts, and
retiring one so no new rules or profiles may point at it while
existing profiles keep pricing from its rules.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.errors import ConflictError, NotFoundError
from frostline.render import row_to_dict
from frostline.tax_schema import require_tax_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_code,
    require_text,
    status_filter,
    where_clause,
)

_audit_jurisdiction = audit.entity_recorder("tax_jurisdiction", "tax.jurisdiction")


def _jurisdiction_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    normalized = require_code(code, field="jurisdiction code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM tax_jurisdictions WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("tax jurisdiction", normalized)
    return row


def _jurisdiction_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    result = row_to_dict(row)
    counts = conn.execute(
        "SELECT "
        "(SELECT COUNT(*) FROM tax_rules WHERE jurisdiction_id = ? "
        " AND status = 'active') AS active_rules, "
        "(SELECT COUNT(*) FROM customer_tax_profiles WHERE jurisdiction_id = ?) "
        " AS customers",
        (int(row["id"]), int(row["id"])),
    ).fetchone()
    result["active_rules"] = int(counts["active_rules"])
    result["customers"] = int(counts["customers"])
    return result


def create_jurisdiction(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a tax jurisdiction under a unique operator code."""
    require_tax_schema(conn)
    clean_code = require_code(code, field="jurisdiction code")
    clean_name = require_text(name, field="jurisdiction name")
    clean_note = optional_text(note, field="note")
    with db.transaction(conn):
        existing = conn.execute(
            "SELECT code FROM tax_jurisdictions WHERE code = ?", (clean_code,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"tax jurisdiction {clean_code} already exists")
        conn.execute(
            "INSERT INTO tax_jurisdictions (code, name, note, created_at) VALUES (?, ?, ?, ?)",
            (clean_code, clean_name, clean_note, now_ts()),
        )
        _audit_jurisdiction(conn, actor, "create", clean_code, {"name": clean_name})
    return get_jurisdiction(conn, clean_code)


def get_jurisdiction(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """One jurisdiction with its active-rule and customer counts."""
    require_tax_schema(conn)
    return _jurisdiction_dict(conn, _jurisdiction_row(conn, code))


def list_jurisdictions(
    conn: sqlite3.Connection, *, status: str | None = None
) -> list[dict[str, Any]]:
    """Jurisdictions by code, optionally filtered by status."""
    require_tax_schema(conn)
    clauses, params = status_filter(status, ("active", "retired"), field="jurisdiction status")
    where = where_clause(clauses)
    rows = conn.execute(
        f"SELECT * FROM tax_jurisdictions {where} ORDER BY code",  # noqa: S608
        params,
    ).fetchall()
    return [_jurisdiction_dict(conn, row) for row in rows]


def retire_jurisdiction(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a jurisdiction: no new rules or profiles may point at it.

    Existing profiles keep pricing from its rules -- retiring stops
    new adoption, it does not strand customers already filed there.
    Retiring twice is a no-op, matching the other registries.
    """
    require_tax_schema(conn)
    with db.transaction(conn):
        row = _jurisdiction_row(conn, code)
        if row["status"] != "retired":
            conn.execute(
                "UPDATE tax_jurisdictions SET status = 'retired', retired_at = ? WHERE id = ?",
                (now_ts(), int(row["id"])),
            )
            _audit_jurisdiction(conn, actor, "retire", str(row["code"]), {})
    return get_jurisdiction(conn, str(row["code"]))
