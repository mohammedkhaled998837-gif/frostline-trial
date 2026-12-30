"""Supplier registry for consumables purchasing.

Split from :mod:`frostline.purchasing` at the registry seam; the
public names are re-exported there so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, cast

from frostline import audit
from frostline.db import transaction
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.purchasing_schema import require_purchasing_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    ListKwargs,
    optional_email,
    optional_text,
    registry_page,
    require_code,
    require_int_range,
    require_text,
)

if TYPE_CHECKING:
    from typing_extensions import Unpack

SUPPLIER_STATUSES = ("active", "closed")

_audit = audit.entity_recorder("supplier", "purchasing.supplier")


# -- suppliers ---------------------------------------------------------


def _supplier_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    cleaned = require_code(code, field="supplier code")
    row = conn.execute("SELECT * FROM suppliers WHERE code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("supplier", cleaned)
    return cast(sqlite3.Row, row)


def _present_supplier(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "code": row["code"],
        "name": row["name"],
        "email": row["email"],
        "payment_terms_days": int(row["payment_terms_days"]),
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "closed_at": row["closed_at"],
    }


def create_supplier(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    email: str | None = None,
    payment_terms_days: int = 30,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a supplier; codes are unique, canonical upper-case."""
    require_purchasing_schema(conn)
    cleaned = require_code(code, field="supplier code")
    cleaned_name = require_text(name, field="supplier name")
    cleaned_email = optional_email(email)
    terms = require_int_range(
        payment_terms_days, field="payment_terms_days", minimum=0, maximum=365
    )
    cleaned_note = optional_text(note, field="note")
    with transaction(conn):
        if conn.execute("SELECT 1 FROM suppliers WHERE code = ?", (cleaned,)).fetchone():
            raise ConflictError(f"supplier already exists: {cleaned}")
        conn.execute(
            "INSERT INTO suppliers (code, name, email, payment_terms_days, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cleaned, cleaned_name, cleaned_email, terms, cleaned_note, now_ts()),
        )
        _audit(conn, actor, "create", cleaned, {"name": cleaned_name, "payment_terms_days": terms})
    return get_supplier(conn, cleaned)


def get_supplier(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_purchasing_schema(conn)
    return _present_supplier(_supplier_row(conn, code))


def list_suppliers(conn: sqlite3.Connection, **kwargs: Unpack[ListKwargs]) -> list[dict[str, Any]]:
    require_purchasing_schema(conn)
    return registry_page(
        conn,
        "suppliers",
        choices=SUPPLIER_STATUSES,
        field="supplier status",
        search_columns=("code", "name", "email"),
        present=_present_supplier,
        default_limit=200,
        **kwargs,
    )


def set_supplier_status(
    conn: sqlite3.Connection, code: str, *, status: str, actor: str | None = None
) -> dict[str, Any]:
    """Close a supplier (no new orders) or reopen one. Idempotent."""
    require_purchasing_schema(conn)
    if status not in SUPPLIER_STATUSES:
        raise ValidationError(f"supplier status must be one of: {', '.join(SUPPLIER_STATUSES)}")
    with transaction(conn):
        row = _supplier_row(conn, code)
        if row["status"] != status:
            conn.execute(
                "UPDATE suppliers SET status = ?, closed_at = ? WHERE id = ?",
                (status, now_ts() if status == "closed" else "", int(row["id"])),
            )
            _audit(conn, actor, "status", row["code"], {"status": status})
    return get_supplier(conn, code)
