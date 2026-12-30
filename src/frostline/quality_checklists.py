"""Checklist templates: reusable HACCP checks with exact ranges.

A checklist item is either a yes/no look (door seal intact) or a numeric
measurement judged against an integer milli-unit range (probe between
-25 and -18 C). Templates retire rather than delete, so inspection
history always points at the checks that were actually run.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from frostline.db import transaction
from frostline.errors import ConflictError, StateError
from frostline.quality_common import (
    audit_checklist,
    fetch_all,
    fetch_one,
    resolve_checklist,
)
from frostline.quality_schema import require_quality_schema
from frostline.render import row_to_dict, rows_to_dicts
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    optional_text,
    require_choice,
    require_code,
    require_text,
    where_clause,
)


def create_checklist(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    description: str | None = None,
    items: Sequence[Mapping[str, Any]] = (),
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a checklist template, optionally with its items, atomically.

    Every item must state its site-defined ``severity_on_fail``;
    no severity is assumed for an item that omits it.
    """
    require_quality_schema(conn)
    normalized = require_code(code, field="checklist code")
    clean_name = require_text(name, field="checklist name")
    clean_description = optional_text(description, field="checklist description")
    validated = [_validate_item(spec) for spec in items]
    with transaction(conn):
        if fetch_one(conn, "SELECT id FROM quality_checklists WHERE code = ?", (normalized,)):
            raise ConflictError(f"checklist code already exists: {normalized}")
        cursor = conn.execute(
            "INSERT INTO quality_checklists (code, name, description, created_at) "
            "VALUES (?, ?, ?, ?)",
            (normalized, clean_name, clean_description, now_ts()),
        )
        checklist_id = int(cursor.lastrowid or 0)
        for position, item in enumerate(validated, start=1):
            _insert_item(conn, checklist_id, position, item)
        audit_checklist(
            conn, actor, "create", checklist_id, {"code": normalized, "items": len(validated)}
        )
    return get_checklist(conn, normalized)


def add_checklist_item(
    conn: sqlite3.Connection,
    checklist_code: str,
    *,
    prompt: str,
    severity_on_fail: str,
    check_type: str = "boolean",
    min_milli: int | None = None,
    max_milli: int | None = None,
    unit: str | None = None,
    required: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Append one item to an active checklist template.

    ``severity_on_fail`` is the site-defined severity a failure of
    this item raises; the operator chooses it, with no default.
    """
    require_quality_schema(conn)
    item = _validate_item(
        {
            "prompt": prompt,
            "check_type": check_type,
            "min_milli": min_milli,
            "max_milli": max_milli,
            "unit": unit,
            "severity_on_fail": severity_on_fail,
            "required": required,
        }
    )
    with transaction(conn):
        checklist = resolve_checklist(conn, checklist_code)
        if checklist["status"] != "active":
            raise StateError(f"checklist {checklist['code']} is retired; no items can be added")
        # Inspections reference the template live, so appending an
        # item would retroactively change what a scheduled or
        # in-progress inspection must evidence. Refuse until every
        # open inspection on this checklist has closed.
        open_inspection = fetch_one(
            conn,
            "SELECT id FROM quality_inspections WHERE checklist_id = ? "
            "AND status IN ('scheduled', 'in_progress') ORDER BY id LIMIT 1",
            (int(checklist["id"]),),
        )
        if open_inspection is not None:
            raise StateError(
                f"checklist {checklist['code']} has open inspection "
                f"{open_inspection['id']}; items cannot change until it closes"
            )
        row = fetch_one(
            conn,
            "SELECT COALESCE(MAX(position), 0) AS top "
            "FROM quality_checklist_items WHERE checklist_id = ?",
            (int(checklist["id"]),),
        )
        position = (int(row["top"]) if row is not None else 0) + 1
        item_id = _insert_item(conn, int(checklist["id"]), position, item)
        audit_checklist(
            conn,
            actor,
            "add_item",
            int(checklist["id"]),
            {"item_id": item_id, "position": position, "prompt": item["prompt"]},
        )
    return get_checklist(conn, str(checklist["code"]))


def retire_checklist(
    conn: sqlite3.Connection, checklist_code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a template: history stays, new schedules are refused."""
    require_quality_schema(conn)
    with transaction(conn):
        checklist = resolve_checklist(conn, checklist_code)
        if checklist["status"] == "retired":
            raise StateError(f"checklist {checklist['code']} is already retired")
        conn.execute(
            "UPDATE quality_checklists SET status = 'retired' WHERE id = ?", (int(checklist["id"]),)
        )
        audit_checklist(
            conn, actor, "retire", int(checklist["id"]), {"code": str(checklist["code"])}
        )
    return get_checklist(conn, str(checklist["code"]))


def get_checklist(conn: sqlite3.Connection, checklist_code: str) -> dict[str, Any]:
    require_quality_schema(conn)
    checklist = resolve_checklist(conn, checklist_code)
    payload = row_to_dict(checklist)
    payload["items"] = rows_to_dicts(
        fetch_all(
            conn,
            "SELECT * FROM quality_checklist_items WHERE checklist_id = ? ORDER BY position",
            (int(checklist["id"]),),
        )
    )
    return payload


def list_checklists(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    require_quality_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("c.status = ?")
        params.append(require_choice(status, ("active", "retired"), field="checklist status"))
    where = where_clause(clauses)
    params.append(limit)
    return rows_to_dicts(
        fetch_all(
            conn,
            "SELECT c.*, COUNT(i.id) AS item_count FROM quality_checklists c "  # noqa: S608
            "LEFT JOIN quality_checklist_items i ON i.checklist_id = c.id "
            f"{where} GROUP BY c.id ORDER BY c.code LIMIT ?",
            tuple(params),
        )
    )


# Item validation and insertion live in ``quality_checklist_items``
# (split for size); re-exported here so existing imports keep working.
from frostline.quality_checklist_items import _insert_item as _insert_item  # noqa: E402, PLC0414
from frostline.quality_checklist_items import _validate_item as _validate_item  # noqa: E402, PLC0414
