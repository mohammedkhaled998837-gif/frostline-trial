"""Cost centres: the buckets budget spend is planned against.

A centre is a hall, the transport desk, head office -- anywhere
spend is owned. Closing a centre stops new budget lines and
actuals naming it; its history stays readable and it can reopen.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.budgets_common import (
    CENTRE_KINDS,
    CENTRE_SELECT,
    CENTRE_STATUSES,
    Connection,
    Record,
    audit_budget,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.errors import ConflictError, NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.sites_common import open_site_id
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_choice, require_code, require_text

__all__ = [
    "centre_dict",
    "centre_row",
    "close_cost_centre",
    "create_cost_centre",
    "get_cost_centre",
    "list_cost_centres",
    "reopen_cost_centre",
]


def centre_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch a cost centre row (with site code) by code or raise."""
    normalized = require_code(code, field="cost centre code")
    row = conn.execute(CENTRE_SELECT + "WHERE c.code = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("cost centre", normalized)
    return row  # type: ignore[no-any-return]


def centre_dict(row: sqlite3.Row) -> Record:
    return row_to_dict(row)


def create_cost_centre(
    conn: Connection,
    *,
    code: str,
    name: str,
    kind: str = "operations",
    site_code: str | None = None,
    manager: str = "",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Create a cost centre; codes are unique estate-wide."""
    require_budgets_schema(conn)
    normalized = require_code(code, field="cost centre code")
    clean_name = require_text(name, field="cost centre name")
    clean_kind = require_choice(kind, CENTRE_KINDS, field="cost centre kind")
    clean_manager = optional_text(manager, field="manager", max_length=120)
    clean_note = optional_text(note, field="note")
    stamp = now_ts()
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM cost_centres WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"cost centre code {normalized} already exists")
        site_id = open_site_id(conn, site_code, noun="cost centres")
        conn.execute(
            "INSERT INTO cost_centres (code, name, kind, site_id, manager, note, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (normalized, clean_name, clean_kind, site_id, clean_manager, clean_note, stamp, stamp),
        )
        audit_budget(
            conn, actor, "budget.centre.create", "cost_centre", normalized, {"kind": clean_kind}
        )
        return centre_dict(centre_row(conn, normalized))


def get_cost_centre(conn: Connection, code: str) -> Record:
    require_budgets_schema(conn)
    return centre_dict(centre_row(conn, code))


def list_cost_centres(
    conn: Connection, *, status: str | None = None, kind: str | None = None
) -> list[Record]:
    require_budgets_schema(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("c.status = ?")
        params.append(require_choice(status, CENTRE_STATUSES, field="cost centre status"))
    if kind is not None:
        clauses.append("c.kind = ?")
        params.append(require_choice(kind, CENTRE_KINDS, field="cost centre kind"))
    sql = CENTRE_SELECT + ("WHERE " + " AND ".join(clauses) + " " if clauses else "")
    rows = conn.execute(sql + "ORDER BY c.code", params).fetchall()
    return [centre_dict(row) for row in rows]


def _set_centre_status(conn: Connection, code: str, *, status: str, actor: str | None) -> Record:
    require_budgets_schema(conn)
    with db_module.transaction(conn):
        row = centre_row(conn, code)
        if row["status"] != status:
            conn.execute(
                "UPDATE cost_centres SET status = ?, updated_at = ? WHERE id = ?",
                (status, now_ts(), int(row["id"])),
            )
            audit_budget(
                conn,
                actor,
                f"budget.centre.{'close' if status == 'closed' else 'reopen'}",
                "cost_centre",
                str(row["code"]),
                {"from_status": str(row["status"]), "to_status": status},
            )
        return centre_dict(centre_row(conn, str(row["code"])))


def close_cost_centre(conn: Connection, code: str, *, actor: str | None = None) -> Record:
    """Close a centre to new lines and actuals; history stays readable."""
    return _set_centre_status(conn, code, status="closed", actor=actor)


def reopen_cost_centre(conn: Connection, code: str, *, actor: str | None = None) -> Record:
    return _set_centre_status(conn, code, status="active", actor=actor)


def active_centre_row(conn: Connection, code: str) -> sqlite3.Row:
    """Fetch a centre that may still take lines and actuals."""
    row = centre_row(conn, code)
    if row["status"] != "active":
        raise StateError(f"cost centre {row['code']} is closed")
    return row
