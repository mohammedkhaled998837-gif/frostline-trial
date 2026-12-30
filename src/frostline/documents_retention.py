"""Retention policies for the document register (split from documents)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_all, transaction
from frostline.documents_common import DISPOSITION_ACTIONS, _policy_row
from frostline.documents_schema import require_documents_schema
from frostline.errors import DatabaseError
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_int_range,
)

_audit_policy = audit.entity_recorder("document_retention_policy", "documents.policy")


def set_retention_policy(
    conn: sqlite3.Connection,
    *,
    category: str,
    retention_years: int,
    disposition_action: str = "destroy",
    description: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create or replace the retention policy for one category."""
    require_documents_schema(conn)
    cleaned_category = require_code(category, field="category")
    years = require_int_range(retention_years, field="retention years", minimum=1, maximum=100)
    action = require_choice(disposition_action, DISPOSITION_ACTIONS, field="disposition action")
    cleaned_description = optional_text(description, field="description")
    stamp = now_ts()
    with transaction(conn):
        existing = _policy_row(conn, cleaned_category)
        if existing is None:
            conn.execute(
                "INSERT INTO document_retention_policies "
                "(category, retention_years, disposition_action, description, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (cleaned_category, years, action, cleaned_description, stamp, stamp),
            )
        else:
            conn.execute(
                "UPDATE document_retention_policies SET retention_years = ?, "
                "disposition_action = ?, description = ?, updated_at = ? "
                "WHERE category = ?",
                (years, action, cleaned_description, stamp, cleaned_category),
            )
        _audit_policy(
            conn,
            actor,
            "set",
            cleaned_category,
            {"retention_years": years, "disposition_action": action},
        )
        row = _policy_row(conn, cleaned_category)
    if row is None:
        raise DatabaseError("retention policy vanished after save")
    return _present_policy(row)


def _present_policy(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "category": row["category"],
        "retention_years": int(row["retention_years"]),
        "disposition_action": row["disposition_action"],
        "description": row["description"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_retention_policies(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every category retention policy, by category."""
    require_documents_schema(conn)
    rows = fetch_all(conn, "SELECT * FROM document_retention_policies ORDER BY category")
    return [_present_policy(row) for row in rows]
