"""Feature flag overrides and change history.

Split from :mod:`frostline.flags` at the size seam; the register
(create/get/list/update) lives there, the per-subject overrides and
the history reader live here, and ``flags`` re-exports these names
so callers see one module.

An override forces one site or customer on or off, whatever the
master switch and rollout say. The subject must exist, setting the
same override again with the same value is a no-op, and every real
change appends a history row and an audit entry in the same
transaction as the change itself.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import DatabaseError, NotFoundError
from frostline.flags import (
    _OVERRIDE_SELECT,
    SUBJECT_TYPES,
    _clean_actor,
    _clean_bool,
    _flag_row,
    _present_override,
    _record_change,
)
from frostline.flags_evaluate import clean_key as _clean_key
from frostline.flags_schema import require_flags_schema
from frostline.timeutil import now_ts
from frostline.validation import require_choice, require_code, require_pagination

__all__ = ["flag_history", "list_overrides", "remove_override", "set_override"]


def _require_subject(conn: sqlite3.Connection, subject_type: str, subject_code: str) -> None:
    table = "sites" if subject_type == "site" else "customers"
    # The table name is one of two literals chosen above, never input.
    row = fetch_one(conn, f"SELECT id FROM {table} WHERE code = ?", (subject_code,))  # noqa: S608
    if row is None:
        raise NotFoundError(subject_type, subject_code)


def set_override(
    conn: sqlite3.Connection,
    key: str,
    *,
    subject_type: str,
    subject_code: str,
    enabled: bool,
    actor: str | None = None,
) -> dict[str, Any]:
    """Force one site or customer on or off, whatever the rollout says.

    The subject must exist. Setting the same override again with
    the same value is a no-op; flipping it is a recorded change.
    """
    require_flags_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_type = require_choice(subject_type, SUBJECT_TYPES, field="subject_type")
    cleaned_code = require_code(subject_code, field="subject_code")
    cleaned_enabled = _clean_bool(enabled, field="enabled")
    with transaction(conn):
        row = _flag_row(conn, cleaned_key)
        _require_subject(conn, cleaned_type, cleaned_code)
        existing = fetch_one(
            conn,
            f"{_OVERRIDE_SELECT} WHERE flag_id = ? AND subject_type = ? AND subject_code = ?",
            (int(row["id"]), cleaned_type, cleaned_code),
        )
        if existing is not None and bool(existing["enabled"]) == cleaned_enabled:
            return _present_override(existing)
        if existing is None:
            cursor = conn.execute(
                "INSERT INTO feature_flag_overrides (flag_id, subject_type, subject_code, "
                "enabled, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    cleaned_type,
                    cleaned_code,
                    int(cleaned_enabled),
                    now_ts(),
                    _clean_actor(actor),
                ),
            )
            override_id = int(cursor.lastrowid or 0)
        else:
            override_id = int(existing["id"])
            conn.execute(
                "UPDATE feature_flag_overrides SET enabled = ? WHERE id = ?",
                (int(cleaned_enabled), override_id),
            )
        _record_change(
            conn,
            flag_id=int(row["id"]),
            key=cleaned_key,
            action="override_set",
            actor=_clean_actor(actor),
            detail={
                "subject_type": cleaned_type,
                "subject_code": cleaned_code,
                "enabled": cleaned_enabled,
            },
        )
        saved = fetch_one(conn, f"{_OVERRIDE_SELECT} WHERE id = ?", (override_id,))
        if saved is None:
            raise DatabaseError("feature flag override vanished after save")
        return _present_override(saved)


def remove_override(
    conn: sqlite3.Connection,
    key: str,
    *,
    subject_type: str,
    subject_code: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Drop an override; removing one that is not there is a no-op."""
    require_flags_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_type = require_choice(subject_type, SUBJECT_TYPES, field="subject_type")
    cleaned_code = require_code(subject_code, field="subject_code")
    with transaction(conn):
        row = _flag_row(conn, cleaned_key)
        existing = fetch_one(
            conn,
            f"{_OVERRIDE_SELECT} WHERE flag_id = ? AND subject_type = ? AND subject_code = ?",
            (int(row["id"]), cleaned_type, cleaned_code),
        )
        removed = existing is not None
        if existing is not None:
            conn.execute("DELETE FROM feature_flag_overrides WHERE id = ?", (int(existing["id"]),))
            _record_change(
                conn,
                flag_id=int(row["id"]),
                key=cleaned_key,
                action="override_removed",
                actor=_clean_actor(actor),
                detail={"subject_type": cleaned_type, "subject_code": cleaned_code},
            )
    return {
        "key": cleaned_key,
        "subject_type": cleaned_type,
        "subject_code": cleaned_code,
        "removed": removed,
    }


def list_overrides(conn: sqlite3.Connection, key: str) -> list[dict[str, Any]]:
    """A flag's overrides, sites before customers, then by code."""
    require_flags_schema(conn)
    row = _flag_row(conn, _clean_key(key))
    return [
        _present_override(override)
        for override in fetch_all(
            conn,
            f"{_OVERRIDE_SELECT} WHERE flag_id = ? ORDER BY subject_type, subject_code",
            (int(row["id"]),),
        )
    ]


def flag_history(
    conn: sqlite3.Connection, key: str, *, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    """A flag's change history, newest first."""
    require_flags_schema(conn)
    require_pagination(limit, offset)
    row = _flag_row(conn, _clean_key(key))
    entries = []
    for entry in fetch_all(
        conn,
        "SELECT id, action, detail, actor, created_at FROM feature_flag_history "
        "WHERE flag_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
        (int(row["id"]), limit, offset),
    ):
        try:
            detail = json.loads(str(entry["detail"]))
        except ValueError:
            raise DatabaseError("corrupt feature flag history detail") from None
        if not isinstance(detail, dict):
            raise DatabaseError("corrupt feature flag history detail")
        entries.append(
            {
                "id": int(entry["id"]),
                "action": str(entry["action"]),
                "detail": detail,
                "actor": str(entry["actor"]),
                "created_at": str(entry["created_at"]),
            }
        )
    return entries
