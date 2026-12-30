"""Shared helpers for feature flags.

Split from :mod:`frostline.flags` at the size seam; the register
(create/get/list), the overrides, and the update writer all use
these cleaners, row presenters, and the change recorder, and
``flags`` re-exports them so callers see one module.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one
from frostline.errors import DatabaseError, NotFoundError, ValidationError
from frostline.flags_evaluate import _FLAG_SELECT
from frostline.timeutil import now_ts
from frostline.validation import actor_name, require_int_range

SUBJECT_TYPES: tuple[str, ...] = ("site", "customer")
_TOKEN_LOOKALIKE = re.compile(r"fl[sk]_[A-Za-z0-9_-]{8,}")


def _scrub(text: str) -> str:
    """Blank anything that looks like a session/API token in free text."""
    return _TOKEN_LOOKALIKE.sub("fls_***", text)


def _clean_actor(actor: str | None) -> str:
    return actor_name(_scrub(actor) if isinstance(actor, str) else actor)


_audit = audit.entity_recorder("feature_flag", "flag")


def _clean_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}")
    return value


def _clean_percent(value: object) -> int:
    return require_int_range(value, field="rollout_percent", minimum=0, maximum=100)  # type: ignore[arg-type]


def _flag_row(conn: sqlite3.Connection, key: str) -> sqlite3.Row:
    row = fetch_one(conn, f"{_FLAG_SELECT} WHERE key = ? COLLATE NOCASE", (key,))
    if row is None:
        raise NotFoundError("feature flag", key)
    return row


def _present(row: sqlite3.Row) -> dict[str, Any]:
    if (
        row["enabled"] not in (0, 1)
        or not isinstance(row["rollout_percent"], int)
        or not (0 <= row["rollout_percent"] <= 100)
    ):
        raise DatabaseError(f"corrupt feature flag row for {str(row['key'])!r}")
    return {
        "id": int(row["id"]),
        "key": str(row["key"]),
        "description": str(row["description"]),
        "enabled": bool(row["enabled"]),
        "rollout_percent": int(row["rollout_percent"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def _present_override(row: sqlite3.Row) -> dict[str, Any]:
    if row["enabled"] not in (0, 1) or str(row["subject_type"]) not in SUBJECT_TYPES:
        raise DatabaseError("corrupt feature flag override row")
    return {
        "id": int(row["id"]),
        "subject_type": str(row["subject_type"]),
        "subject_code": str(row["subject_code"]),
        "enabled": bool(row["enabled"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
    }


def _record_change(
    conn: sqlite3.Connection,
    *,
    flag_id: int,
    key: str,
    action: str,
    actor: str | None,
    detail: dict[str, Any],
) -> None:
    """Append the history row and the audit entry for one change."""
    conn.execute(
        "INSERT INTO feature_flag_history (flag_id, action, detail, actor, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (flag_id, action, json.dumps(detail, sort_keys=True), _clean_actor(actor), now_ts()),
    )
    _audit(conn, _clean_actor(actor), action, key, detail)
