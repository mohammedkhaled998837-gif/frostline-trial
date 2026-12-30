"""Checklist templates for customer onboarding.

Split from :mod:`frostline.onboarding` at the template seam; the
public names are re-exported there so callers keep one import.

Templates are immutable once created — a changed checklist is a new
template, and the old one is retired — so a case always shows the
exact checklist it was opened under.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import ConflictError, ValidationError
from frostline.onboarding_common import TEMPLATE_STATUSES, clean_item, template_row
from frostline.onboarding_schema import require_onboarding_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    paged_select,
    require_choice,
    require_code,
    require_int_range,
    require_text,
    status_search_clauses,
)

_audit = audit.entity_recorder("onboarding_template", "onboarding.template")


def create_template(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    items: list[dict[str, Any]],
    review_interval_days: int = 365,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a checklist template with its document items."""
    require_onboarding_schema(conn)
    cleaned = require_code(code, field="template code")
    cleaned_name = require_text(name, field="template name")
    interval = require_int_range(
        review_interval_days, field="review_interval_days", minimum=30, maximum=1825
    )
    cleaned_note = optional_text(note, field="note")
    if not isinstance(items, list) or not items:
        raise ValidationError("a template needs at least one document item")
    if len(items) > 100:
        raise ValidationError("a template may name at most 100 document items")
    cleaned_items = [clean_item(item) for item in items]
    codes = [item["item_code"] for item in cleaned_items]
    if len(set(codes)) != len(codes):
        raise ValidationError("template item codes must be unique")
    with transaction(conn):
        if conn.execute("SELECT 1 FROM onboarding_templates WHERE code = ?", (cleaned,)).fetchone():
            raise ConflictError(f"onboarding template already exists: {cleaned}")
        cursor = conn.execute(
            "INSERT INTO onboarding_templates "
            "(code, name, review_interval_days, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (cleaned, cleaned_name, interval, cleaned_note, now_ts()),
        )
        template_id = int(cursor.lastrowid or 0)
        for item in cleaned_items:
            conn.execute(
                "INSERT INTO onboarding_template_items "
                "(template_id, item_code, label, kind, required, requires_expiry) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    template_id,
                    item["item_code"],
                    item["label"],
                    item["kind"],
                    int(item["required"]),
                    int(item["requires_expiry"]),
                ),
            )
        _audit(conn, actor, "create", cleaned, {"name": cleaned_name, "items": codes})
    return get_template(conn, cleaned)


def get_template(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_onboarding_schema(conn)
    row = template_row(conn, code)
    items = conn.execute(
        "SELECT * FROM onboarding_template_items WHERE template_id = ? ORDER BY item_code",
        (int(row["id"]),),
    ).fetchall()
    return {
        "code": row["code"],
        "name": row["name"],
        "status": row["status"],
        "review_interval_days": int(row["review_interval_days"]),
        "note": row["note"],
        "items": [
            {
                "item_code": item["item_code"],
                "label": item["label"],
                "kind": item["kind"],
                "required": bool(item["required"]),
                "requires_expiry": bool(item["requires_expiry"]),
            }
            for item in items
        ],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
    }


def list_templates(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    require_onboarding_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=TEMPLATE_STATUSES,
        field="template status",
        search=search,
        search_columns=("code", "name"),
    )
    rows = paged_select(
        conn,
        "SELECT t.*, (SELECT COUNT(*) FROM onboarding_template_items i "
        "WHERE i.template_id = t.id) AS item_count "
        "FROM onboarding_templates t",
        clauses,
        params,
        order_by="t.code",
        limit=limit,
        offset=offset,
    )
    return [
        {
            "code": row["code"],
            "name": row["name"],
            "status": row["status"],
            "review_interval_days": int(row["review_interval_days"]),
            "item_count": int(row["item_count"]),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def set_template_status(
    conn: sqlite3.Connection, code: str, *, status: str, actor: str | None = None
) -> dict[str, Any]:
    """Retire a template (no new cases) or reactivate it. Idempotent."""
    require_onboarding_schema(conn)
    cleaned_status = require_choice(status, TEMPLATE_STATUSES, field="template status")
    with transaction(conn):
        row = template_row(conn, code)
        if row["status"] != cleaned_status:
            conn.execute(
                "UPDATE onboarding_templates SET status = ?, retired_at = ? WHERE id = ?",
                (cleaned_status, now_ts() if cleaned_status == "retired" else "", int(row["id"])),
            )
            _audit(conn, actor, "status", row["code"], {"status": cleaned_status})
    return get_template(conn, code)
