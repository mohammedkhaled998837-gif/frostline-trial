"""Address-book handlers for snapshot import (version 21).

A contact is named by its name within its kind and reconciles
normally (archived is reversible, and archiving never frees the
name). Its channels are an ordered list, so a method is named by
its contact, type, and position slot: editing or reordering the
list converges slot by slot under ``update``, while a channel
the snapshot no longer carries is left in place, as with every
other child set. Tags are named by contact and label.

Row shapes are judged canonical, exactly as the service stores
them: spacing-collapsed names, lower-cased emails, digit-only
phones, lowercase tag labels. After the tags land, every named
contact is re-judged as a whole -- at least one reachable
channel, bounded channels with contiguous positions, bounded
tags -- because a contact with no channel is a document the
service could never have produced.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.contacts import KINDS, MAX_CHANNELS, MAX_TAGS, STATUSES, _clean_tags
from frostline.errors import ValidationError
from frostline.interchange_import_common import _required_timestamp, _text
from frostline.validation import optional_text, require_choice

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _free(row: dict[str, Any], field: str, *, max_length: int) -> str:
    return optional_text(_text(row, field), field=field, max_length=max_length)


def import_contacts(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        name = _contact_name(row)
        kind = require_choice(_text(row, "kind"), KINDS, field="kind")
        created = _required_timestamp(row, "created_at")
        updated = _required_timestamp(row, "updated_at")
        if updated < created:
            raise ValidationError(f"contact {name}/{kind} was updated before it was created")
        values = (
            name,
            kind,
            _free(row, "organisation", max_length=200),
            _free(row, "notes", max_length=2000),
            require_choice(_text(row, "status", default="active"), STATUSES, field="status"),
            created,
            _free(row, "created_by", max_length=80),
            updated,
            _free(row, "updated_by", max_length=80),
        )
        existing_row = imp.conn.execute(
            "SELECT id FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ?",
            (name, kind),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        imp.upsert(
            "contacts",
            f"{name}/{kind}",
            existing,
            insert_sql=(
                "INSERT INTO contacts (name, kind, organisation, notes, "
                "status, created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=values,
            update_sql=(
                "UPDATE contacts SET name = ?, kind = ?, organisation = ?, "
                "notes = ?, status = ?, created_at = ?, created_by = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?"
            ),
            update_params=(*values, existing),
        )

    imp._each("contacts", rows, handle)


def import_contact_tags(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        parent = _contact_parent(imp, row)
        raw = _text(row, "tag")
        cleaned = _clean_tags([raw])
        if not cleaned or raw != cleaned[0]:
            raise ValidationError(f"tag {raw!r} is not canonical")
        tag = cleaned[0]
        contact_id = int(parent["id"])
        existing_row = imp.conn.execute(
            "SELECT contact_id FROM contact_tags WHERE contact_id = ? AND tag = ?",
            (contact_id, tag),
        ).fetchone()
        existing = contact_id if existing_row is not None else None
        imp.upsert(
            "contact_tags",
            f"contact {parent['name']}/{parent['kind']}/{tag}",
            existing,
            insert_sql="INSERT INTO contact_tags (contact_id, tag) VALUES (?, ?)",
            insert_params=(contact_id, tag),
            update_sql=("UPDATE contact_tags SET tag = ? WHERE contact_id = ? AND tag = ?"),
            update_params=(tag, contact_id, tag),
        )

    imp._each("contact_tags", rows, handle)


def validate_contact_coherence(
    imp: _Importer,
    contacts: list[Any],
    methods: list[Any],
    tags: list[Any],
) -> None:
    """Re-judge named contacts once channels and tags have landed."""
    named: dict[tuple[str, str], None] = {}
    for rows, name_field, kind_field in (
        (contacts, "name", "kind"),
        (methods, "contact_name", "contact_kind"),
        (tags, "contact_name", "contact_kind"),
    ):
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                name = _contact_name(row, name_field)
                kind = require_choice(_text(row, kind_field), KINDS, field=kind_field)
            except ValidationError:
                continue  # the row handler already recorded the error
            named[(name, kind)] = None
    for name, kind in named:
        parent = imp.conn.execute(
            "SELECT id FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ?",
            (name, kind),
        ).fetchone()
        if parent is None:
            continue
        contact_id = int(parent["id"])
        label = f"contact {name}/{kind}"
        channels = imp.conn.execute(
            "SELECT method_type, position FROM contact_methods "
            "WHERE contact_id = ? ORDER BY method_type, position",
            (contact_id,),
        ).fetchall()
        if not channels:
            imp.errors.append(
                {
                    "entity": "contacts",
                    "key": label,
                    "error": "has no email or phone channel",
                }
            )
            continue
        for method_type in _METHOD_TYPES:
            positions = [
                int(entry["position"]) for entry in channels if entry["method_type"] == method_type
            ]
            if len(positions) > MAX_CHANNELS:
                imp.errors.append(
                    {
                        "entity": "contact_methods",
                        "key": label,
                        "error": f"carries {len(positions)} {method_type}s, "
                        f"more than the {MAX_CHANNELS} the service allows",
                    }
                )
            elif positions != list(range(len(positions))):
                imp.errors.append(
                    {
                        "entity": "contact_methods",
                        "key": label,
                        "error": f"{method_type} positions {positions} are not contiguous from 0",
                    }
                )
        tag_count = imp.conn.execute(
            "SELECT COUNT(*) FROM contact_tags WHERE contact_id = ?", (contact_id,)
        ).fetchone()[0]
        if int(tag_count) > MAX_TAGS:
            imp.errors.append(
                {
                    "entity": "contact_tags",
                    "key": label,
                    "error": f"carries {tag_count} tags, more than the "
                    f"{MAX_TAGS} the service allows",
                }
            )


# Channel handlers live in ``contacts_import_methods`` (split
# for size); re-exported here so callers have one import.
from frostline.contacts_import_methods import (  # noqa: E402,F401
    _METHOD_TYPES,
    _contact_name,
    _contact_parent,
    _method_row,
    import_contact_methods,
)
