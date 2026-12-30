"""Editing document register metadata.

Split from :mod:`frostline.documents` at the update seam; the
public name is re-exported there so callers keep one import. Only
draft or in-review documents can be edited: approved documents are
controlled and obsolete documents are history.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import transaction
from frostline.documents_common import _audit, _row, _site_id, present
from frostline.documents_schema import require_documents_schema
from frostline.errors import StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import require_code, require_int_range, require_text

__all__ = [
    "update_document",
]


def update_document(
    conn: sqlite3.Connection,
    number: str,
    *,
    title: str | None = None,
    category: str | None = None,
    owner: str | None = None,
    site_code: str | None = None,
    clear_site: bool = False,
    review_interval_months: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Edit register metadata while the document is still a draft.

    Approved documents are controlled: changing what they are means
    a new version, not an edit. Obsolete documents are history.
    """
    require_documents_schema(conn)
    if not isinstance(clear_site, bool):
        raise ValidationError(f"clear_site must be true or false, got {clear_site!r}")
    if clear_site and site_code is not None:
        raise ValidationError("clear_site and site_code cannot both be named")
    with transaction(conn):
        row = _row(conn, number)
        if row["status"] not in ("draft", "in_review"):
            raise StateError(
                f"document {row['number']} is {row['status']}; "
                "only draft or in-review documents can be edited"
            )
        assignments: list[str] = []
        params: list[object] = []
        changed: dict[str, Any] = {}
        if title is not None:
            changed["title"] = require_text(title, field="title", max_length=300)
        if category is not None:
            changed["category"] = require_code(category, field="category")
        if owner is not None:
            changed["owner"] = require_text(owner, field="owner", max_length=120)
        if review_interval_months is not None:
            changed["review_interval_months"] = require_int_range(
                review_interval_months,
                field="review interval months",
                minimum=1,
                maximum=120,
            )
        for field_name, value in changed.items():
            assignments.append(f"{field_name} = ?")
            params.append(value)
        if clear_site:
            assignments.append("site_id = NULL")
            changed["site_code"] = None
        elif site_code is not None:
            assignments.append("site_id = ?")
            params.append(_site_id(conn, site_code))
            changed["site_code"] = require_code(site_code, field="site code")
        if not assignments:
            raise ValidationError("nothing to update")
        assignments.append("updated_at = ?")
        params.append(now_ts())
        params.append(row["number"])
        conn.execute(
            f"UPDATE documents SET {', '.join(assignments)} WHERE number = ?",  # noqa: S608
            params,
        )
        _audit(conn, actor, "documents.update", str(row["number"]), changed)
        return present(conn, _row(conn, str(row["number"])))
