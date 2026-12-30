"""Feature flags: switches, percentage rollout, and overrides.

Evaluation lives in :mod:`frostline.flags_evaluate`, the
override writers plus history reader in
:mod:`frostline.flags_overrides`, the update writer in
:mod:`frostline.flags_update`, and the shared cleaners,
presenters, and change recorder in
:mod:`frostline.flags_helpers`; all are re-exported here so
callers see one module.

A flag gates a behaviour that is being introduced gradually: a new
picking flow, a stricter expiry rule, an experimental report. The
evaluation rules are deliberately boring and total, so every caller
gets the same answer for the same inputs:

1. A customer override, when one exists for the evaluating
   customer, decides outright.
2. Otherwise a site override decides outright.
3. Otherwise the master switch decides: off means off for
   everyone, whatever the rollout percent says.
4. Otherwise the rollout decides: the subject's deterministic hash
   bucket (0-99) must fall below ``rollout_percent``. The bucket is
   a hash of ``"<key>:<subject>"``, so it is stable across calls,
   processes, and restarts, and raising the percent only ever adds
   subjects. A rollout below 100 with no subject to hash is off --
   there is nobody to bucket.

The subject defaults to the customer code, then the site code, when
the caller does not name one explicitly, so site- and
customer-scoped evaluations still bucket consistently. An unknown
flag evaluates to off with reason ``unknown_flag`` rather than
raising: a flag check in a hot path must never crash the operation
it gates, and off is the safe default.

Every mutation -- creation, update, override set or removed --
appends a ``feature_flag_history`` row and an audit entry inside
the same transaction as the change itself, with existence checks
judged under the write lock.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError
from frostline.flags_evaluate import (
    _FLAG_SELECT,
    bucket_for,
    evaluate,
    evaluate_all,
)
from frostline.flags_evaluate import _OVERRIDE_SELECT as _OVERRIDE_SELECT  # noqa: PLC0414
from frostline.flags_evaluate import clean_key as _clean_key
from frostline.flags_schema import require_flags_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_pagination, where_clause

__all__ = [
    "SUBJECT_TYPES",
    "bucket_for",
    "create_flag",
    "evaluate",
    "evaluate_all",
    "flag_history",
    "get_flag",
    "list_flags",
    "list_overrides",
    "remove_override",
    "set_override",
    "update_flag",
]


def create_flag(
    conn: sqlite3.Connection,
    key: str,
    *,
    description: str = "",
    enabled: bool = False,
    rollout_percent: int = 0,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a flag, off and at 0% rollout unless told otherwise."""
    require_flags_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_description = _scrub(optional_text(description, field="description", max_length=500))
    cleaned_enabled = _clean_bool(enabled, field="enabled")
    cleaned_percent = _clean_percent(rollout_percent)
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn, "SELECT id FROM feature_flags WHERE key = ? COLLATE NOCASE", (cleaned_key,)
        )
        if clash is not None:
            raise ConflictError(f"a feature flag named {cleaned_key!r} already exists")
        cursor = conn.execute(
            "INSERT INTO feature_flags (key, description, enabled, rollout_percent, "
            "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_key,
                cleaned_description,
                int(cleaned_enabled),
                cleaned_percent,
                created,
                _clean_actor(actor),
                created,
                _clean_actor(actor),
            ),
        )
        flag_id = int(cursor.lastrowid or 0)
        _record_change(
            conn,
            flag_id=flag_id,
            key=cleaned_key,
            action="created",
            actor=_clean_actor(actor),
            detail={"enabled": cleaned_enabled, "rollout_percent": cleaned_percent},
        )
        row = _flag_row(conn, cleaned_key)
    return _present(row)


def get_flag(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    """One flag with its overrides, oldest override first."""
    require_flags_schema(conn)
    row = _flag_row(conn, _clean_key(key))
    result = _present(row)
    result["overrides"] = [
        _present_override(override)
        for override in fetch_all(
            conn,
            f"{_OVERRIDE_SELECT} WHERE flag_id = ? ORDER BY subject_type, subject_code",
            (int(row["id"]),),
        )
    ]
    return result


def list_flags(
    conn: sqlite3.Connection,
    *,
    enabled: bool | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Flags by key, optionally only enabled or only disabled ones."""
    require_flags_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if enabled is not None:
        clauses.append("enabled = ?")
        params.append(int(_clean_bool(enabled, field="enabled")))
    rows = fetch_all(
        conn,
        f"{_FLAG_SELECT} {where_clause(clauses)} ORDER BY key LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present(row) for row in rows]


# The shared helpers are implemented in flags_helpers and
# re-exported here; this import must come before the ones below
# because flags_overrides and flags_update import those helpers
# from this module.
from frostline.flags_helpers import _TOKEN_LOOKALIKE as _TOKEN_LOOKALIKE  # noqa: E402, PLC0414
from frostline.flags_helpers import SUBJECT_TYPES as SUBJECT_TYPES  # noqa: E402, PLC0414
from frostline.flags_helpers import _audit as _audit  # noqa: E402, PLC0414
from frostline.flags_helpers import _clean_actor as _clean_actor  # noqa: E402, PLC0414
from frostline.flags_helpers import _clean_bool as _clean_bool  # noqa: E402, PLC0414
from frostline.flags_helpers import _clean_percent as _clean_percent  # noqa: E402, PLC0414
from frostline.flags_helpers import _flag_row as _flag_row  # noqa: E402, PLC0414
from frostline.flags_helpers import _present as _present  # noqa: E402, PLC0414
from frostline.flags_helpers import _present_override as _present_override  # noqa: E402, PLC0414
from frostline.flags_helpers import _record_change as _record_change  # noqa: E402, PLC0414
from frostline.flags_helpers import _scrub as _scrub  # noqa: E402, PLC0414

# Overrides/history and the update writer are implemented in
# flags_overrides and flags_update, which import the shared helpers
# above from this module; the re-exports therefore have to come
# after those definitions.
from frostline.flags_overrides import (  # noqa: E402
    flag_history,
    list_overrides,
    remove_override,
    set_override,
)
from frostline.flags_update import update_flag  # noqa: E402
