"""Feature flag updates: description, master switch, and rollout.

Split from :mod:`frostline.flags` at the size seam; the register
(create/get/list) and the shared helpers live there, the update
writer lives here, and ``flags`` re-exports it so callers see one
module.

Only fields actually passed change; an update that changes
nothing writes no history. A real change appends a history row
and an audit entry in the same transaction as the change itself.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import transaction
from frostline.flags import (
    _clean_actor,
    _clean_bool,
    _clean_percent,
    _flag_row,
    _present,
    _record_change,
    _scrub,
)
from frostline.flags_evaluate import clean_key as _clean_key
from frostline.flags_schema import require_flags_schema
from frostline.timeutil import now_ts
from frostline.validation import optional_text

__all__ = ["update_flag"]


def update_flag(
    conn: sqlite3.Connection,
    key: str,
    *,
    description: str | None = None,
    enabled: bool | None = None,
    rollout_percent: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Change a flag's description, master switch, or rollout.

    Only fields actually passed change; an update that changes
    nothing writes no history. The result carries ``changed``: the
    field names that moved.
    """
    require_flags_schema(conn)
    cleaned_key = _clean_key(key)
    with transaction(conn):
        row = _flag_row(conn, cleaned_key)
        current = _present(row)
        wanted: dict[str, Any] = {}
        if description is not None:
            wanted["description"] = _scrub(
                optional_text(description, field="description", max_length=500)
            )
        if enabled is not None:
            wanted["enabled"] = _clean_bool(enabled, field="enabled")
        if rollout_percent is not None:
            wanted["rollout_percent"] = _clean_percent(rollout_percent)
        changed = {field: value for field, value in wanted.items() if current[field] != value}
        if changed:
            assignments = ", ".join(f"{field} = ?" for field in changed)
            values = [
                int(value) if isinstance(value, bool) else value for value in changed.values()
            ]
            # Field names come from the fixed wanted set above, never input.
            conn.execute(
                f"UPDATE feature_flags SET {assignments}, updated_at = ?, updated_by = ? "  # noqa: S608
                "WHERE id = ?",
                (*values, now_ts(), _clean_actor(actor), int(row["id"])),
            )
            _record_change(
                conn,
                flag_id=int(row["id"]),
                key=cleaned_key,
                action="updated",
                actor=_clean_actor(actor),
                detail={
                    field: {"from": current[field], "to": value} for field, value in changed.items()
                },
            )
            row = _flag_row(conn, cleaned_key)
    result = _present(row)
    result["changed"] = sorted(changed)
    return result
