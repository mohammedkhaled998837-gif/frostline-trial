"""Address book: the people operators ring and write to.

A contact is a named person (or switchboard) at a customer,
supplier, or carrier, with ordered email/phone channels (first of
each is primary), tags, and notes -- never a billing account.

Identity is the name within its kind, case-insensitively with
spacing collapsed. Archiving retires a contact without freeing
the name; reactivating restores it, and archived contacts refuse
edits. A contact must keep at least one channel, though a shared
inbox or switchboard may sit on several contacts. Phones are
stored canonically (optional ``+``, then digits); emails are
lower-cased and commas refused (two recipients nobody named).
Cleaning and stored-row judgement live in ``contacts_common``;
editing and archiving live in :mod:`frostline.contacts_edit` and
are re-exported here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline.contacts_common import (
    KINDS,
    MAX_CHANNELS,
    MAX_TAGS,
    STATUSES,
    clean_actor,
    clean_channels,
    clean_email,
    clean_name,
    clean_notes,
    clean_organisation,
    clean_phone,
    clean_tags,
    refuse_hostile_text,
    require_channel,
)
from frostline.contacts_edit import (
    _audit,
    _contact_row,
    _present,
    _store_channels,
    _store_tags,
)
from frostline.contacts_schema import require_contacts_schema
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, ValidationError
from frostline.timeutil import creation_stamps, now_ts
from frostline.validation import like_term, require_choice, require_pagination, where_clause

_CONTACT_SELECT = "SELECT * FROM contacts"

# Private aliases: interchange handlers judge imported rows with
# the same cleaners the service writes with.
_clean_email = clean_email
_clean_name = clean_name
_clean_phone = clean_phone
_clean_tags = clean_tags

__all__ = [
    "KINDS",
    "MAX_CHANNELS",
    "MAX_TAGS",
    "STATUSES",
    "archive_contact",
    "create_contact",
    "get_contact",
    "list_contacts",
    "reactivate_contact",
    "search_contacts",
    "update_contact",
]


def create_contact(
    conn: sqlite3.Connection,
    name: str,
    kind: str = "other",
    *,
    organisation: str = "",
    emails: Sequence[str] | None = None,
    phones: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
    notes: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a contact with at least one reachable channel."""
    require_contacts_schema(conn)
    cleaned_name = clean_name(name)
    cleaned_kind = require_choice(kind, KINDS, field="kind")
    cleaned_organisation = clean_organisation(organisation)
    cleaned_notes = clean_notes(notes)
    cleaned_emails = clean_channels(emails, "email")
    cleaned_phones = clean_channels(phones, "phone")
    cleaned_tags = clean_tags(tags)
    cleaned_actor = clean_actor(actor)
    require_channel(cleaned_emails, cleaned_phones)
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT id, status FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ?",
            (cleaned_name, cleaned_kind),
        )
        if clash is not None:
            hint = (
                "; it is archived, reactivate it instead"
                if str(clash["status"]) == "archived"
                else ""
            )
            raise ConflictError(
                f"a {cleaned_kind} contact named {cleaned_name!r} already exists{hint}"
            )
        cursor = conn.execute(
            "INSERT INTO contacts (name, kind, organisation, notes, status, "
            "created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                cleaned_name,
                cleaned_kind,
                cleaned_organisation,
                cleaned_notes,
                *creation_stamps(created, cleaned_actor),
            ),
        )
        contact_id = int(cursor.lastrowid or 0)
        _store_channels(conn, contact_id, cleaned_emails, cleaned_phones)
        _store_tags(conn, contact_id, cleaned_tags)
        detail = {"emails": cleaned_emails, "phones": cleaned_phones, "tags": cleaned_tags}
        _audit(conn, cleaned_actor, "created", f"{cleaned_name}/{cleaned_kind}", detail)
        row = _contact_row(conn, cleaned_name, cleaned_kind)
    return _present(conn, row)


def get_contact(conn: sqlite3.Connection, name: str, kind: str = "other") -> dict[str, Any]:
    """One contact with every channel and tag."""
    require_contacts_schema(conn)
    row = _contact_row(conn, clean_name(name), require_choice(kind, KINDS, field="kind"))
    return _present(conn, row)


def list_contacts(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    status: str | None = "active",
    tag: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Contacts by name, filtered; ``status=None`` lists every status."""
    require_contacts_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if kind is not None:
        clauses.append("kind = ?")
        params.append(require_choice(kind, KINDS, field="kind"))
    if status is not None:
        clauses.append("status = ?")
        params.append(require_choice(status, STATUSES, field="status"))
    if tag is not None:
        clauses.append("id IN (SELECT contact_id FROM contact_tags WHERE tag = ?)")
        params.append(clean_tags([tag])[0])
    rows = fetch_all(
        conn,
        f"{_CONTACT_SELECT} {where_clause(clauses)} ORDER BY name, kind LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present(conn, row) for row in rows]


def search_contacts(
    conn: sqlite3.Connection,
    query: str,
    *,
    kind: str | None = None,
    include_archived: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Find contacts by any detail; the query is literal, never a pattern."""
    require_contacts_schema(conn)
    require_pagination(limit, offset)
    if not isinstance(query, str) or not query.strip():
        raise ValidationError("search query must not be empty")
    refuse_hostile_text(query, field="search query")
    collapsed = " ".join(query.split())
    if len(collapsed) > 200:
        raise ValidationError("search query must be at most 200 characters")
    if not isinstance(include_archived, bool):
        raise ValidationError(f"include_archived must be true or false, got {include_archived!r}")
    term = like_term(collapsed)
    clauses = [
        "(name LIKE ? ESCAPE '\\' OR organisation LIKE ? ESCAPE '\\' "
        "OR notes LIKE ? ESCAPE '\\' "
        "OR id IN (SELECT contact_id FROM contact_methods WHERE value LIKE ? ESCAPE '\\') "
        "OR id IN (SELECT contact_id FROM contact_tags WHERE tag LIKE ? ESCAPE '\\'))"
    ]
    params: list[object] = [term, term, term, term, term]
    if kind is not None:
        clauses.append("kind = ?")
        params.append(require_choice(kind, KINDS, field="kind"))
    if not include_archived:
        clauses.append("status = 'active'")
    rows = fetch_all(
        conn,
        f"{_CONTACT_SELECT} {where_clause(clauses)} ORDER BY name, kind LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [_present(conn, row) for row in rows]


# Editing/lifecycle names live in contacts_edit; re-exported so
# existing imports from this module keep working unchanged.
from frostline.contacts_edit import (  # noqa: E402
    archive_contact,
    reactivate_contact,
    update_contact,
)
