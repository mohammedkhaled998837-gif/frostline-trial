"""Saved-view lifecycle: update, default selection, and deletion.

Split from :mod:`frostline.views` for size; creation and listing
stay there, and the names here are re-exported from there so
callers see one saved-views module. Mutations address a view by
owner, entity, and name, judge the stored row before writing, and
audit in the same transaction as the change.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from frostline.db import fetch_one, transaction
from frostline.errors import ConflictError
from frostline.timeutil import now_ts
from frostline.validation import require_choice
from frostline.views import (
    _SELECT,
    _audit,
    _clear_default,
    _judged_row,
    _mutation_head,
    _view_mutation,
    _view_row,
)
from frostline.views_common import (
    ENTITIES,
    _clean_bool,
    _clean_filter,
    _clean_name,
    _clean_owner,
    _present,
)
from frostline.views_schema import require_views_schema


def update_view(
    conn: sqlite3.Connection,
    name: str,
    entity: str,
    *,
    owner: str | None = None,
    new_name: str | None = None,
    filter_value: Mapping[str, Any] | str | None = None,
    shared: bool | None = None,
    make_default: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit a view; ``None`` keeps a field, a no-op writes no audit.

    ``make_default=False`` clears the default flag, leaving the
    owner with no default for the entity until one is set.
    """
    cleaned_owner, cleaned_entity, cleaned_name, cleaned_actor = _mutation_head(
        conn, name, entity, owner, actor
    )
    cleaned_new_name = _clean_name(new_name) if new_name is not None else None
    canonical = _clean_filter(filter_value)[1] if filter_value is not None else None
    cleaned_shared = _clean_bool(shared, field="shared") if shared is not None else None
    cleaned_default = (
        _clean_bool(make_default, field="make_default") if make_default is not None else None
    )
    with transaction(conn):
        # A corrupt stored view is refused before any write.
        row, _presented = _judged_row(conn, cleaned_owner, cleaned_entity, cleaned_name)
        final_name = cleaned_new_name if cleaned_new_name is not None else str(row["name"])
        final_filter = canonical if canonical is not None else str(row["filter_json"])
        final_shared = cleaned_shared if cleaned_shared is not None else bool(row["shared"])
        final_default = cleaned_default if cleaned_default is not None else bool(row["is_default"])
        changed = [
            field
            for field, before, after in (
                ("name", str(row["name"]), final_name),
                ("filter", str(row["filter_json"]), final_filter),
                ("shared", bool(row["shared"]), final_shared),
                ("is_default", bool(row["is_default"]), final_default),
            )
            if before != after
        ]
        if not changed:
            return {**_present(row), "changed": []}
        if "name" in changed:
            clash = fetch_one(
                conn,
                "SELECT id FROM saved_views WHERE owner = ? COLLATE NOCASE "
                "AND entity = ? AND name = ? COLLATE NOCASE AND id <> ?",
                (cleaned_owner, cleaned_entity, final_name, int(row["id"])),
            )
            if clash is not None:
                raise ConflictError(
                    f"{cleaned_owner} already has a {cleaned_entity} view named {final_name!r}"
                )
        if final_default and not bool(row["is_default"]):
            _clear_default(conn, cleaned_owner, cleaned_entity)
        conn.execute(
            "UPDATE saved_views SET name = ?, filter_json = ?, shared = ?, "
            "is_default = ?, updated_at = ?, updated_by = ? WHERE id = ?",
            (
                final_name,
                final_filter,
                int(final_shared),
                int(final_default),
                now_ts(),
                cleaned_actor,
                int(row["id"]),
            ),
        )
        _audit(
            conn,
            actor,
            "updated",
            (cleaned_owner, cleaned_entity, final_name),
            {"changed": changed},
        )
        updated = _view_row(conn, cleaned_owner, cleaned_entity, final_name)
    return {**_present(updated), "changed": changed}


def set_default_view(
    conn: sqlite3.Connection,
    name: str,
    entity: str,
    *,
    owner: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Make one view the owner's default for its entity (idempotent)."""
    with _view_mutation(conn, name, entity, owner, actor) as (head, row, presented):
        # Judged before the healthy default is cleared.
        cleaned_owner, cleaned_entity, cleaned_name, cleaned_actor = head
        if bool(row["is_default"]):
            return {**presented, "changed": []}
        _clear_default(conn, cleaned_owner, cleaned_entity)
        conn.execute(
            "UPDATE saved_views SET is_default = 1, updated_at = ?, updated_by = ? WHERE id = ?",
            (now_ts(), cleaned_actor, int(row["id"])),
        )
        _audit(conn, actor, "default_set", (cleaned_owner, cleaned_entity, cleaned_name), {})
        updated = _view_row(conn, cleaned_owner, cleaned_entity, cleaned_name)
    return {**_present(updated), "changed": ["is_default"]}


def get_default_view(
    conn: sqlite3.Connection,
    entity: str,
    *,
    owner: str | None = None,
    actor: str | None = None,
) -> dict[str, Any] | None:
    """The owner's default view for an entity, or ``None`` if unset."""
    require_views_schema(conn)
    cleaned_owner = _clean_owner(owner, actor)
    cleaned_entity = require_choice(entity, ENTITIES, field="entity")
    row = fetch_one(
        conn,
        f"{_SELECT} WHERE owner = ? COLLATE NOCASE AND entity = ? AND is_default = 1",
        (cleaned_owner, cleaned_entity),
    )
    return _present(row) if row is not None else None


def delete_view(
    conn: sqlite3.Connection,
    name: str,
    entity: str,
    *,
    owner: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Delete a view outright; deleting the default leaves none."""
    with _view_mutation(conn, name, entity, owner, actor) as (head, row, presented):
        cleaned_owner, cleaned_entity, cleaned_name, _cleaned_actor = head
        conn.execute("DELETE FROM saved_views WHERE id = ?", (int(row["id"]),))
        detail = {"was_default": bool(row["is_default"]), "shared": bool(row["shared"])}
        _audit(conn, actor, "deleted", (cleaned_owner, cleaned_entity, cleaned_name), detail)
    return {**presented, "deleted": True}
