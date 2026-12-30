"""Document version ledger: listing revisions and adding new ones.

Split seam from :mod:`frostline.documents`, which re-exports
everything here so callers see one documents module. Adding a
version to an approved document starts a new revision cycle back
in ``draft``; an obsolete document or one on legal hold cannot be
revised. Every mutation is audited (``documents.*``) inside the
write transaction.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all, transaction
from frostline.documents_common import _audit, _row, present
from frostline.documents_schema import require_documents_schema
from frostline.errors import StateError
from frostline.timeutil import now_ts
from frostline.validation import require_text


def list_versions(conn: sqlite3.Connection, number: str) -> list[dict[str, Any]]:
    """The version ledger of one document, oldest first."""
    require_documents_schema(conn)
    row = _row(conn, number)
    rows = fetch_all(
        conn,
        "SELECT * FROM document_versions WHERE document_id = ? ORDER BY version_no",
        (row["id"],),
    )
    return [
        {
            "version_no": int(version["version_no"]),
            "change_summary": version["change_summary"],
            "author": version["author"],
            "created_at": version["created_at"],
            "superseded_at": version["superseded_at"],
            "current": int(version["version_no"]) == int(row["current_version"]),
        }
        for version in rows
    ]


def add_version(
    conn: sqlite3.Connection,
    number: str,
    *,
    change_summary: str,
    author: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add a revision; an approved document returns to ``draft``."""
    require_documents_schema(conn)
    summary = require_text(change_summary, field="change summary", max_length=500)
    stamp = now_ts()
    with transaction(conn):
        row = _row(conn, number)
        if row["status"] == "obsolete":
            raise StateError(f"document {row['number']} is obsolete and cannot be revised")
        if row["legal_hold"]:
            raise StateError(
                f"document {row['number']} is on legal hold; "
                "its version ledger is frozen until the hold is released"
            )
        cleaned_author = (
            require_text(author, field="author", max_length=120)
            if author is not None
            else str(row["owner"])
        )
        new_version = int(row["current_version"]) + 1
        conn.execute(
            "UPDATE document_versions SET superseded_at = ? "
            "WHERE document_id = ? AND version_no = ?",
            (stamp, row["id"], row["current_version"]),
        )
        conn.execute(
            "INSERT INTO document_versions "
            "(document_id, version_no, change_summary, author, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (row["id"], new_version, summary, cleaned_author, stamp),
        )
        was_approved = row["status"] == "approved"
        conn.execute(
            "UPDATE documents SET current_version = ?, status = 'draft', "
            "effective_date = '', review_due_date = '', approved_at = '', "
            "approved_by = '', updated_at = ? WHERE id = ?",
            (new_version, stamp, row["id"]),
        )
        _audit(
            conn,
            actor,
            "documents.version.add",
            str(row["number"]),
            {"version_no": new_version, "was_approved": was_approved},
        )
        return present(conn, _row(conn, str(row["number"])))
