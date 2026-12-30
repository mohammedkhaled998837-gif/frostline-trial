"""Document register: controlled documents, versions, retention.

A document moves ``draft`` -> ``in_review`` -> ``approved`` ->
``obsolete``. Approval stamps the effective date and the next
review date (effective date plus the document's review interval).
Adding a version to an approved document starts a new revision
cycle back in ``draft``; acknowledgements recorded against the old
version stay as history and the new version needs its own.

Retention is policy per category. The disposition due date of an
obsolete document is derived -- obsolete date plus the category's
retention years -- so tightening a policy re-judges every obsolete
document in that category at once. A legal hold blocks disposition
whatever the dates say, and a category without a policy is never
disposable until someone sets one: the register would rather keep
paper too long than destroy evidence early.

Every mutation is audited (``documents.*``) and every check runs
inside the write transaction, so two operators approving or
disposing the same document cannot both win. The workflow
transitions live in :mod:`frostline.documents_workflow`,
acknowledgement tracking in
:mod:`frostline.documents_acknowledgements`, and the version
ledger in :mod:`frostline.documents_versions`; all are re-exported
here so callers have one module to import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all, transaction
from frostline.documents_acknowledgements import acknowledge, require_acknowledgements
from frostline.documents_common import (
    DISPOSITION_ACTIONS,
    DISPOSITION_METHODS,
    DOCUMENT_STATUSES,
    SELECT_DOCUMENT,
    _audit,
    _row,
    _site_id,
    add_months,
    add_years,
    disposition_due_date,
    present,
)
from frostline.documents_schema import require_documents_schema
from frostline.documents_workflow import (
    approve_document,
    dispose_document,
    make_obsolete,
    place_legal_hold,
    release_legal_hold,
    return_to_draft,
    submit_for_review,
)
from frostline.errors import ValidationError
from frostline.numbering import next_document_number
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    code_clause,
    require_code,
    require_int_range,
    require_text,
    status_filter,
    where_clause,
)

__all__ = [
    "DISPOSITION_ACTIONS",
    "DISPOSITION_METHODS",
    "DOCUMENT_STATUSES",
    "acknowledge",
    "add_months",
    "add_version",
    "add_years",
    "approve_document",
    "create_document",
    "dispose_document",
    "disposition_due_date",
    "get_document",
    "list_documents",
    "list_retention_policies",
    "list_versions",
    "make_obsolete",
    "place_legal_hold",
    "present",
    "release_legal_hold",
    "require_acknowledgements",
    "return_to_draft",
    "set_retention_policy",
    "submit_for_review",
    "update_document",
]


# -- register ----------------------------------------------------------


def create_document(
    conn: sqlite3.Connection,
    *,
    title: str,
    category: str,
    owner: str,
    site_code: str | None = None,
    review_interval_months: int = 12,
    change_summary: str = "Initial version",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a new document in ``draft`` at version 1."""
    require_documents_schema(conn)
    cleaned_title = require_text(title, field="title", max_length=300)
    cleaned_category = require_code(category, field="category")
    cleaned_owner = require_text(owner, field="owner", max_length=120)
    interval = require_int_range(
        review_interval_months, field="review interval months", minimum=1, maximum=120
    )
    summary = require_text(change_summary, field="change summary", max_length=500)
    stamp = now_ts()
    with transaction(conn):
        site_id = _site_id(conn, site_code)
        number = next_document_number(conn, prefix="DOC", table="documents")
        cursor = conn.execute(
            "INSERT INTO documents (number, title, category, owner, site_id, "
            "review_interval_months, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                cleaned_title,
                cleaned_category,
                cleaned_owner,
                site_id,
                interval,
                stamp,
                stamp,
            ),
        )
        conn.execute(
            "INSERT INTO document_versions "
            "(document_id, version_no, change_summary, author, created_at) "
            "VALUES (?, 1, ?, ?, ?)",
            (int(cursor.lastrowid or 0), summary, cleaned_owner, stamp),
        )
        _audit(
            conn,
            actor,
            "documents.create",
            number,
            {"title": cleaned_title, "category": cleaned_category, "owner": cleaned_owner},
        )
        return present(conn, _row(conn, number))


def get_document(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    """One document with its version ledger."""
    require_documents_schema(conn)
    row = _row(conn, number)
    result = present(conn, row)
    result["versions"] = list_versions(conn, number)
    return result


def list_documents(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    category: str | None = None,
    site_code: str | None = None,
    owner: str | None = None,
    legal_hold: bool | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Register rows, newest first, optionally filtered."""
    require_documents_schema(conn)
    capped = capped_limit(limit)
    clauses, params = status_filter(status, DOCUMENT_STATUSES, field="status", column="d.status")
    code_clause(clauses, params, "d.category", category, field="category")
    code_clause(clauses, params, "s.code", site_code, field="site code")
    if owner is not None:
        clauses.append("d.owner = ?")
        params.append(require_text(owner, field="owner", max_length=120))
    if legal_hold is not None:
        if not isinstance(legal_hold, bool):
            raise ValidationError(f"legal_hold must be true or false, got {legal_hold!r}")
        clauses.append("d.legal_hold = ?")
        params.append(1 if legal_hold else 0)
    rows = fetch_all(
        conn,
        f"{SELECT_DOCUMENT} {where_clause(clauses)} ORDER BY d.number DESC LIMIT ?",
        (*params, capped),
    )
    return [present(conn, row) for row in rows]


# Retention policies live in ``documents_retention``, metadata
# edits in ``documents_update``, and the version ledger in
# ``documents_versions`` (split for size); all re-exported here so
# callers see one documents module.
from frostline.documents_retention import (  # noqa: E402
    list_retention_policies,
    set_retention_policy,
)
from frostline.documents_update import update_document  # noqa: E402  (re-exported)
from frostline.documents_versions import add_version, list_versions  # noqa: E402
