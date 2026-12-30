"""Contact row lookup and presentation.

Split out of :mod:`frostline.contacts_edit` (which re-exports these
helpers) so editing and lifecycle stay readable. Both halves of the
address book read through them: a stored contact is judged by the
cleaners in :mod:`frostline.contacts_common` before it is shown.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.contacts_common import judge_stored
from frostline.db import fetch_all, fetch_one
from frostline.errors import NotFoundError


def _contact_row(conn: sqlite3.Connection, name: str, kind: str) -> sqlite3.Row:
    row = fetch_one(
        conn,
        "SELECT * FROM contacts WHERE name = ? COLLATE NOCASE AND kind = ?",
        (name, kind),
    )
    if row is None:
        raise NotFoundError(f"{kind} contact", name)
    return row


def _present(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    contact_id = int(row["id"])
    channels: dict[str, list[tuple[int, object]]] = {"email": [], "phone": []}
    for entry in fetch_all(
        conn,
        "SELECT method_type, value, position FROM contact_methods "
        "WHERE contact_id = ? ORDER BY method_type, position",
        (contact_id,),
    ):
        if entry["method_type"] in channels:
            channels[str(entry["method_type"])].append((entry["position"], entry["value"]))
        else:  # a method type the cleaners never write
            channels["email"].append((-1, entry["value"]))
    tags = [
        entry["tag"]
        for entry in fetch_all(
            conn, "SELECT tag FROM contact_tags WHERE contact_id = ? ORDER BY tag", (contact_id,)
        )
    ]
    emails, phones, judged_tags = judge_stored(row, channels, tags)
    text_fields = (
        "name",
        "kind",
        "organisation",
        "notes",
        "status",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
    )
    return {
        "id": contact_id,
        **{field: str(row[field]) for field in text_fields},
        "emails": emails,
        "phones": phones,
        "primary_email": emails[0] if emails else "",
        "primary_phone": phones[0] if phones else "",
        "tags": judged_tags,
    }


def _presented_result(
    conn: sqlite3.Connection, saved: sqlite3.Row, changed: list[str] | bool
) -> dict[str, Any]:
    """Present the saved contact with what the mutation changed."""
    result = _present(conn, saved)
    result["changed"] = changed
    return result
