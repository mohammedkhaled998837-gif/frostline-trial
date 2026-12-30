"""Notification message templates: versioned wording per channel.

A template is the wording of one outbound message on one channel --
the excursion alert email, its SMS twin, the webhook body a
customer's system consumes. Subject and body carry ``{placeholder}``
slots that the sender fills at render time::

    Chamber {chamber} is at {temperature} C, above its {limit} C limit.

Rendering is strict in both directions. A missing variable is an
error naming what is missing, because sending "Chamber {chamber}
is warm" to a customer is worse than not sending. An extra
variable is also an error, because it almost always means the
caller renamed something and the template never got the memo.
Preview is the one lenient path: missing variables render as
``<name>`` markers so an operator can eyeball the wording before
wiring a sender to it.

Content is versioned and versions are immutable. Revising appends
a version and points the template at it; rolling back points at an
older version, and the next revision still numbers past every
version ever saved, so version numbers are never reused. Archiving
retires a template: it keeps its history but refuses to render.
The placeholder grammar and input cleaning live in
:mod:`frostline.templates_common`; revision, rollback, archiving,
and version listing live in :mod:`frostline.templates_lifecycle`
and are re-exported here.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError
from frostline.templates_common import (
    CHANNELS,
    REGISTER_SELECT,
    STATUSES,
    clean_content,
    clean_free_text,
    extract_placeholders,
    present_register,
    template_row,
    version_row,
)
from frostline.templates_common import clean_key as _clean_key
from frostline.templates_lifecycle import _actor, _audit, _result
from frostline.templates_render import preview_template, render_template
from frostline.templates_schema import require_templates_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    require_choice,
    require_pagination,
    require_positive_int,
    where_clause,
)

__all__ = [
    "CHANNELS",
    "STATUSES",
    "archive_template",
    "create_template",
    "extract_placeholders",
    "get_template",
    "list_templates",
    "list_versions",
    "preview_template",
    "reactivate_template",
    "render_template",
    "revise_template",
    "rollback_template",
]


def create_template(
    conn: sqlite3.Connection,
    key: str,
    channel: str,
    *,
    subject: str = "",
    body: str,
    description: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a template at version 1 on one channel."""
    require_templates_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    cleaned_subject, cleaned_body, placeholders = clean_content(cleaned_channel, subject, body)
    cleaned_description = clean_free_text(description, field="description", max_length=500)
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT id FROM message_templates WHERE key = ? COLLATE NOCASE AND channel = ?",
            (cleaned_key, cleaned_channel),
        )
        if clash is not None:
            raise ConflictError(
                f"a {cleaned_channel} template named {cleaned_key!r} already exists"
            )
        cursor = conn.execute(
            "INSERT INTO message_templates (key, channel, description, status, "
            "current_version, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, 'active', 1, ?, ?, ?, ?)",
            (
                cleaned_key,
                cleaned_channel,
                cleaned_description,
                created,
                _actor(actor),
                created,
                _actor(actor),
            ),
        )
        template_id = int(cursor.lastrowid or 0)
        conn.execute(
            "INSERT INTO message_template_versions (template_id, version, subject, body, "
            "placeholders, note, created_at, created_by) VALUES (?, 1, ?, ?, ?, '', ?, ?)",
            (
                template_id,
                cleaned_subject,
                cleaned_body,
                json.dumps(placeholders),
                created,
                _actor(actor),
            ),
        )
        detail = {"version": 1, "placeholders": placeholders}
        _audit(conn, actor, "created", f"{cleaned_key}/{cleaned_channel}", detail)
        row = template_row(conn, cleaned_key, cleaned_channel)
        version = version_row(conn, template_id, 1)
    return _result(row, version)


def get_template(
    conn: sqlite3.Connection, key: str, channel: str, *, version: int | None = None
) -> dict[str, Any]:
    """One template with a version's wording and its version list.

    ``version`` defaults to the current version; naming an older
    one shows exactly what that version said.
    """
    require_templates_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    row = template_row(conn, cleaned_key, cleaned_channel)
    wanted = (
        int(row["current_version"])
        if version is None
        else require_positive_int(version, field="version")
    )
    result = _result(row, version_row(conn, int(row["id"]), wanted))
    result["versions"] = [
        {
            "version": int(entry["version"]),
            "note": str(entry["note"]),
            "is_current": int(entry["version"]) == int(row["current_version"]),
            "created_at": str(entry["created_at"]),
            "created_by": str(entry["created_by"]),
        }
        for entry in fetch_all(
            conn,
            "SELECT version, note, created_at, created_by FROM message_template_versions "
            "WHERE template_id = ? ORDER BY version",
            (int(row["id"]),),
        )
    ]
    return result


def list_templates(
    conn: sqlite3.Connection,
    *,
    channel: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Templates by key then channel, optionally filtered."""
    require_templates_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if channel is not None:
        clauses.append("channel = ?")
        params.append(require_choice(channel, CHANNELS, field="channel"))
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, STATUSES, field="status"))
    rows = fetch_all(
        conn,
        f"{REGISTER_SELECT} {where_clause(clauses)} ORDER BY key, channel LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [present_register(row) for row in rows]


# Lifecycle names live in templates_lifecycle; re-exported so
# existing imports from this module keep working unchanged.
from frostline.templates_lifecycle import (  # noqa: E402
    archive_template,
    list_versions,
    reactivate_template,
    revise_template,
    rollback_template,
)
