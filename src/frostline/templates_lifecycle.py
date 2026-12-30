"""Template lifecycle: rollback, archiving, version history.

Creation and lookup live in :mod:`frostline.templates`, which
re-exports the public names here so existing imports are unchanged.
Revision and the shared audit/actor/result helpers live in
:mod:`frostline.templates_revision` and are re-exported here.
Versions stay immutable: revising appends, rolling back only
repoints, and archiving retires a template without touching its
history.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all, transaction
from frostline.templates_common import (
    CHANNELS,
    present_version,
    template_row,
    version_row,
)
from frostline.templates_common import clean_key as _clean_key
from frostline.templates_rows import VERSION_SELECT
from frostline.templates_schema import require_templates_schema
from frostline.validation import (
    require_choice,
    require_pagination,
    require_positive_int,
)

__all__ = [
    "archive_template",
    "list_versions",
    "reactivate_template",
    "revise_template",
    "rollback_template",
]


def rollback_template(
    conn: sqlite3.Connection, key: str, channel: str, *, version: int, actor: str | None = None
) -> dict[str, Any]:
    """Point the template back at an older version's wording.

    History is untouched: the versions rolled away from stay saved,
    and the next revision numbers past all of them. Rolling to the
    version already current is a no-op.
    """
    require_templates_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    wanted = require_positive_int(version, field="version")
    with transaction(conn):
        row = template_row(conn, cleaned_key, cleaned_channel)
        _require_active(row, cleaned_key, cleaned_channel, "roll it back")
        target = version_row(conn, int(row["id"]), wanted)
        moved = wanted != int(row["current_version"])
        if moved:
            conn.execute(
                "UPDATE message_templates SET current_version = ? WHERE id = ?",
                (wanted, int(row["id"])),
            )
            _touch(conn, int(row["id"]), actor)
            detail = {"from_version": int(row["current_version"]), "version": wanted}
            _audit(conn, actor, "rolled_back", f"{cleaned_key}/{cleaned_channel}", detail)
        saved = template_row(conn, cleaned_key, cleaned_channel)
    result = _result(saved, target)
    result["rolled_back"] = moved
    return result


def _set_status(
    conn: sqlite3.Connection, key: str, channel: str, status: str, actor: str | None
) -> dict[str, Any]:
    require_templates_schema(conn)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    with transaction(conn):
        row = template_row(conn, cleaned_key, cleaned_channel)
        changed = str(row["status"]) != status
        if changed:
            conn.execute(
                "UPDATE message_templates SET status = ? WHERE id = ?",
                (status, int(row["id"])),
            )
            _touch(conn, int(row["id"]), actor)
            action = "archived" if status == "archived" else "reactivated"
            detail = {"version": int(row["current_version"])}
            _audit(conn, actor, action, f"{cleaned_key}/{cleaned_channel}", detail)
        saved = template_row(conn, cleaned_key, cleaned_channel)
        current = version_row(conn, int(row["id"]), int(saved["current_version"]))
    result = _result(saved, current)
    result["changed"] = changed
    return result


def archive_template(
    conn: sqlite3.Connection, key: str, channel: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a template: history kept, rendering refused."""
    return _set_status(conn, key, channel, "archived", actor)


def reactivate_template(
    conn: sqlite3.Connection, key: str, channel: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Bring an archived template back into service."""
    return _set_status(conn, key, channel, "active", actor)


def list_versions(
    conn: sqlite3.Connection, key: str, channel: str, *, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    """Every saved wording, oldest first."""
    require_templates_schema(conn)
    require_pagination(limit, offset)
    cleaned_key = _clean_key(key)
    cleaned_channel = require_choice(channel, CHANNELS, field="channel")
    row = template_row(conn, cleaned_key, cleaned_channel)
    return [
        present_version(entry, current_version=int(row["current_version"]))
        for entry in fetch_all(
            conn,
            f"{VERSION_SELECT} WHERE template_id = ? ORDER BY version LIMIT ? OFFSET ?",
            (int(row["id"]), limit, offset),
        )
    ]


# Revision and the shared helpers live in templates_revision
# (split for size); re-exported here so existing imports keep
# working. rollback_template and _set_status above read _audit,
# _require_active, _result, and _touch back from this namespace
# at call time, so this import must stay.
from frostline.templates_revision import (  # noqa: E402, I001
    _actor as _actor,  # noqa: PLC0414
    _audit as _audit,  # noqa: PLC0414
    _require_active as _require_active,  # noqa: PLC0414
    _result as _result,  # noqa: PLC0414
    _touch as _touch,  # noqa: PLC0414
    revise_template,
)
