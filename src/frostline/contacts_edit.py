"""Contact editing and lifecycle: update, archive, reactivate.

Creation, lookup, listing, and search live in
:mod:`frostline.contacts`, which re-exports the public names here
so existing imports are unchanged. The audit and channel/tag
storage helpers also live here because both halves read and write
through them; row lookup and presentation live in
:mod:`frostline.contacts_presentation`, re-exported below.
Archived contacts refuse edits; reactivating restores them with
channels intact.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from frostline import audit
from frostline.contacts_common import (
    KINDS,
    clean_actor,
    clean_channels,
    clean_name,
    clean_notes,
    clean_organisation,
    clean_tags,
    require_channel,
)
from frostline.contacts_schema import require_contacts_schema
from frostline.db import fetch_one, transaction
from frostline.errors import ConflictError, StateError
from frostline.timeutil import now_ts
from frostline.validation import require_choice

__all__ = [
    "archive_contact",
    "reactivate_contact",
    "update_contact",
]


_audit = audit.entity_recorder("contact", "contact")


def _store_channels(
    conn: sqlite3.Connection, contact_id: int, emails: list[str], phones: list[str]
) -> None:
    conn.execute("DELETE FROM contact_methods WHERE contact_id = ?", (contact_id,))
    for method_type, values in (("email", emails), ("phone", phones)):
        for position, value in enumerate(values):
            conn.execute(
                "INSERT INTO contact_methods (contact_id, method_type, value, position) "
                "VALUES (?, ?, ?, ?)",
                (contact_id, method_type, value, position),
            )


def _store_tags(conn: sqlite3.Connection, contact_id: int, tags: list[str]) -> None:
    conn.execute("DELETE FROM contact_tags WHERE contact_id = ?", (contact_id,))
    for tag in tags:
        conn.execute("INSERT INTO contact_tags (contact_id, tag) VALUES (?, ?)", (contact_id, tag))


@contextmanager
def _contact_mutation(
    conn: sqlite3.Connection, name: str, kind: str, actor: str | None
) -> Iterator[tuple[tuple[str, str, str], sqlite3.Row, dict[str, Any]]]:
    """Open a contact mutation: the schema gate, cleaned identity
    and actor in that order, then the judged stored contact inside
    its transaction, so editing and status changes share the gate."""
    require_contacts_schema(conn)
    cleaned_name = clean_name(name)
    cleaned_kind = require_choice(kind, KINDS, field="kind")
    cleaned_actor = clean_actor(actor)
    with transaction(conn):
        row = _contact_row(conn, cleaned_name, cleaned_kind)
        yield (cleaned_name, cleaned_kind, cleaned_actor), row, _present(conn, row)


def update_contact(
    conn: sqlite3.Connection,
    name: str,
    kind: str = "other",
    *,
    new_name: str | None = None,
    new_kind: str | None = None,
    organisation: str | None = None,
    emails: Sequence[str] | None = None,
    phones: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
    notes: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit a contact; ``None`` fields keep their values.

    Channel/tag lists replace wholesale (empty clears); ``changed``
    names what moved, and a no-op writes no audit entry. A corrupt
    stored contact is refused before anything is written.
    """
    with _contact_mutation(conn, name, kind, actor) as (head, row, current):
        cleaned_name, cleaned_kind, cleaned_actor = head
        if current["status"] != "active":
            raise StateError(
                f"contact {cleaned_name!r} is archived; reactivate it first to edit it"
            )
        contact_id = int(row["id"])
        # The lookup spelling never renames: only an explicit
        # new_name moves the stored name.
        target_name = current["name"] if new_name is None else clean_name(new_name)
        target_kind = (
            cleaned_kind if new_kind is None else require_choice(new_kind, KINDS, field="kind")
        )
        if (target_name.lower(), target_kind) != (current["name"].lower(), cleaned_kind):
            clash = fetch_one(
                conn,
                "SELECT id FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ? AND id <> ?",
                (target_name, target_kind, contact_id),
            )
            if clash is not None:
                raise ConflictError(f"a {target_kind} contact named {target_name!r} already exists")
        target_organisation = (
            current["organisation"] if organisation is None else clean_organisation(organisation)
        )
        target_notes = current["notes"] if notes is None else clean_notes(notes)
        target_emails = current["emails"] if emails is None else clean_channels(emails, "email")
        target_phones = current["phones"] if phones is None else clean_channels(phones, "phone")
        target_tags = current["tags"] if tags is None else clean_tags(tags)
        require_channel(target_emails, target_phones)
        comparisons = (
            ("name", target_name, current["name"]),
            ("kind", target_kind, cleaned_kind),
            ("organisation", target_organisation, current["organisation"]),
            ("emails", target_emails, current["emails"]),
            ("phones", target_phones, current["phones"]),
            ("tags", target_tags, current["tags"]),
            ("notes", target_notes, current["notes"]),
        )
        changed = [field for field, target, stored in comparisons if target != stored]
        if changed:
            conn.execute(
                "UPDATE contacts SET name = ?, kind = ?, organisation = ?, notes = ?, "
                "updated_at = ?, updated_by = ? WHERE id = ?",
                (
                    target_name,
                    target_kind,
                    target_organisation,
                    target_notes,
                    now_ts(),
                    cleaned_actor,
                    contact_id,
                ),
            )
            if "emails" in changed or "phones" in changed:
                _store_channels(conn, contact_id, target_emails, target_phones)
            if "tags" in changed:
                _store_tags(conn, contact_id, target_tags)
            detail = {"changed": changed, "from": f"{cleaned_name}/{cleaned_kind}"}
            _audit(conn, cleaned_actor, "updated", f"{target_name}/{target_kind}", detail)
        saved = _contact_row(conn, target_name, target_kind)
    return _presented_result(conn, saved, changed)


def _set_status(
    conn: sqlite3.Connection, name: str, kind: str, status: str, actor: str | None
) -> dict[str, Any]:
    with _contact_mutation(conn, name, kind, actor) as (head, row, current):
        cleaned_name, cleaned_kind, cleaned_actor = head
        changed = current["status"] != status
        if changed:
            conn.execute(
                "UPDATE contacts SET status = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                (status, now_ts(), cleaned_actor, int(row["id"])),
            )
            action = "archived" if status == "archived" else "reactivated"
            _audit(conn, cleaned_actor, action, f"{current['name']}/{cleaned_kind}", {})
        saved = _contact_row(conn, cleaned_name, cleaned_kind)
    return _presented_result(conn, saved, changed)


def archive_contact(
    conn: sqlite3.Connection, name: str, kind: str = "other", *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a contact: hidden from lists and search, name kept."""
    return _set_status(conn, name, kind, "archived", actor)


def reactivate_contact(
    conn: sqlite3.Connection, name: str, kind: str = "other", *, actor: str | None = None
) -> dict[str, Any]:
    """Bring an archived contact back with its channels intact."""
    return _set_status(conn, name, kind, "active", actor)


# Row lookup and presentation live in ``contacts_presentation``
# (split for size); re-exported here so existing imports -- including
# the private helpers ``contacts`` reads through -- keep working.
from frostline.contacts_presentation import _contact_row as _contact_row  # noqa: E402, PLC0414
from frostline.contacts_presentation import _present as _present  # noqa: E402, PLC0414
from frostline.contacts_presentation import (  # noqa: E402
    _presented_result as _presented_result,  # noqa: PLC0414
)
