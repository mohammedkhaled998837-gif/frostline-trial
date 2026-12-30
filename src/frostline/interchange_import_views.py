"""Saved-view handler for snapshot import (version 22).

A view is named by its owner, entity, and name and reconciles
normally: views are convenience, not evidence, so nothing about
one is terminal. Row shapes are judged canonical, exactly as the
service stores them -- spacing-collapsed name and owner, an
allowlisted entity, and filter JSON in its canonical spelling
(sorted keys, compact separators, validated values), so a
document the service could never have produced is refused typed
instead of stored.

The one-default rule is judged across the whole document: two
defaults for one owner and entity are refused, while a default
arriving over a different stored default clears the stored one,
the same move ``set_default_view`` makes. Clearing only happens
on a row that actually writes, so ``skip`` and ``fail`` leave
the stored default untouched.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import _canonical, _flag, _required_timestamp, _text
from frostline.validation import optional_text, require_choice
from frostline.views_common import ENTITIES, _clean_filter, _clean_name, _clean_owner

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _view_row(row: dict[str, Any]) -> tuple[str, str, str, str, int, int, str, str, str, str]:
    name = _canonical(row, "name", _clean_name(_text(row, "name")))
    entity = require_choice(_text(row, "entity"), ENTITIES, field="entity")
    owner = _canonical(row, "owner", _clean_owner(_text(row, "owner"), None))
    raw_filter = _text(row, "filter_json", default="{}")
    _, canonical_filter = _clean_filter(raw_filter)
    if raw_filter != canonical_filter:
        raise ValidationError(f"filter_json {raw_filter!r} is not canonical")
    created = _required_timestamp(row, "created_at")
    updated = _required_timestamp(row, "updated_at")
    if updated < created:
        raise ValidationError(
            f"saved view {owner}/{entity}/{name} was updated before it was created"
        )
    return (
        name,
        entity,
        canonical_filter,
        owner,
        _flag(row, "shared", default=0),
        _flag(row, "is_default", default=0),
        created,
        optional_text(_text(row, "created_by"), field="created_by", max_length=80),
        updated,
        optional_text(_text(row, "updated_by"), field="updated_by", max_length=80),
    )


def import_saved_views(imp: _Importer, rows: list[Any]) -> None:
    # Pre-scan the document for the one-default rule: which view
    # each owner/entity names as default. A second, different
    # default in the same document is refused on its own row.
    defaults: dict[tuple[str, str], str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            values = _view_row(row)
        except ValidationError:
            continue  # the row handler records the error
        if values[5]:
            key = (values[3].lower(), values[1])
            defaults.setdefault(key, values[0].lower())

    def handle(row: dict[str, Any]) -> None:
        values = _view_row(row)
        name, entity, owner, is_default = values[0], values[1], values[3], values[5]
        label = f"{owner}/{entity}/{name}"
        if is_default and defaults.get((owner.lower(), entity)) != name.lower():
            raise ValidationError(f"{owner} already has a default {entity} view in the snapshot")
        existing_row = imp.conn.execute(
            "SELECT id FROM saved_views WHERE owner = ? COLLATE NOCASE "
            "AND entity = ? AND name = ? COLLATE NOCASE",
            (owner, entity, name),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None

        def clear_stored_default() -> None:
            if is_default:
                imp.conn.execute(
                    "UPDATE saved_views SET is_default = 0 "
                    "WHERE owner = ? COLLATE NOCASE AND entity = ? "
                    "AND is_default = 1 AND name != ? COLLATE NOCASE",
                    (owner, entity, name),
                )

        if existing is None:
            clear_stored_default()
            imp.conn.execute(
                "INSERT INTO saved_views (name, entity, filter_json, owner, "
                "shared, is_default, created_at, created_by, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            imp.counts["saved_views"]["created"] += 1
            imp.created_keys.add(("saved_views", label))
        elif imp.conflict("saved_views", label) == "update":
            clear_stored_default()
            imp.conn.execute(
                "UPDATE saved_views SET name = ?, entity = ?, filter_json = ?, "
                "owner = ?, shared = ?, is_default = ?, created_at = ?, "
                "created_by = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                (*values, existing),
            )
            imp.counts["saved_views"]["updated"] += 1

    imp._each("saved_views", rows, handle)
