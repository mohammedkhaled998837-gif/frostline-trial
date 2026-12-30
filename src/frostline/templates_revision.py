"""Template revision: saving new wording as the next version.

Split from :mod:`frostline.templates_lifecycle` at the size seam;
that module re-exports these names so existing imports are
unchanged. The shared audit/actor/result helpers also live here
because both halves of the lifecycle write through them. Versions
stay immutable: revising appends, and a wording match saves
nothing.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import DatabaseError, StateError
from frostline.templates_common import clean_content, clean_free_text
from frostline.templates_common import clean_key as _clean_key
from frostline.templates_rows import (
    CHANNELS,
    present_register,
    present_version,
    template_row,
    version_row,
)
from frostline.templates_schema import require_templates_schema
from frostline.timeutil import now_ts
from frostline.validation import actor_name
from frostline.validation_filters import require_choice

__all__ = ["revise_template"]


_audit = audit.entity_recorder("message_template", "template")


def _actor(actor: str | None) -> str:
    return clean_free_text(actor_name(actor), field="actor", max_length=80)


def _touch(conn: sqlite3.Connection, template_id: int, actor: str | None) -> None:
    conn.execute(
        "UPDATE message_templates SET updated_at = ?, updated_by = ? WHERE id = ?",
        (now_ts(), _actor(actor), template_id),
    )


def _result(row: sqlite3.Row, version: sqlite3.Row) -> dict[str, Any]:
    """Register plus one version's wording, the usual result shape."""
    result = present_register(row)
    result.update(present_version(version, current_version=int(row["current_version"])))
    return result


def _require_active(row: sqlite3.Row, key: str, channel: str, verb: str) -> None:
    if str(row["status"]) != "active":
        raise StateError(f"template {key}/{channel} is archived; reactivate it first to {verb}")


def revise_template(
    conn: sqlite3.Connection,
    key: str,
    channel: str,
    *,
    subject: str | None = None,
    body: str | None = None,
    description: str | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Save new wording as the next version and point at it.

    Fields left as ``None`` keep their current values. A revision
    whose wording matches the current version saves nothing (a
    description-only change updates the register without a new
    version); the result's ``changed`` names what moved.
    """
    require_templates_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    cleaned_note = clean_free_text(note, field="note", max_length=500)
    with transaction(conn):
        row = template_row(conn, cleaned_key, cleaned_channel)
        _require_active(row, cleaned_key, cleaned_channel, "revise it")
        current = version_row(conn, int(row["id"]), int(row["current_version"]))
        new_subject, new_body, placeholders = clean_content(
            cleaned_channel,
            str(current["subject"]) if subject is None else subject,
            str(current["body"]) if body is None else body,
        )
        changed: list[str] = []
        if description is not None:
            cleaned_description = clean_free_text(description, field="description", max_length=500)
            if cleaned_description != str(row["description"]):
                conn.execute(
                    "UPDATE message_templates SET description = ? WHERE id = ?",
                    (cleaned_description, int(row["id"])),
                )
                changed.append("description")
        wording_changed = (new_subject, new_body) != (str(current["subject"]), str(current["body"]))
        version = int(row["current_version"])
        if wording_changed:
            highest = fetch_one(
                conn,
                "SELECT MAX(version) AS highest FROM message_template_versions "
                "WHERE template_id = ?",
                (int(row["id"]),),
            )
            if highest is None or highest["highest"] is None:
                raise DatabaseError(f"template {cleaned_key!r} has no recorded versions")
            version = int(highest["highest"]) + 1
            conn.execute(
                "INSERT INTO message_template_versions (template_id, version, subject, body, "
                "placeholders, note, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    version,
                    new_subject,
                    new_body,
                    json.dumps(placeholders),
                    cleaned_note,
                    now_ts(),
                    _actor(actor),
                ),
            )
            conn.execute(
                "UPDATE message_templates SET current_version = ? WHERE id = ?",
                (version, int(row["id"])),
            )
            changed.append("wording")
        if changed:
            _touch(conn, int(row["id"]), actor)
            detail = {
                "from_version": int(row["current_version"]),
                "version": version,
                "changed": changed,
                "placeholders": placeholders,
            }
            action = "revised" if wording_changed else "updated"
            _audit(conn, actor, action, f"{cleaned_key}/{cleaned_channel}", detail)
        saved = template_row(conn, cleaned_key, cleaned_channel)
        saved_version = version_row(conn, int(row["id"]), version)
    result = _result(saved, saved_version)
    result["changed"] = changed
    return result
