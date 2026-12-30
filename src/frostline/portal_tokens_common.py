"""Shared constants and row presentation for portal tokens.

Split out of :mod:`frostline.portal_tokens` so the reports module
can present token rows exactly the way the service does without a
circular import; the service re-exports these names.
"""

from __future__ import annotations

import sqlite3
from typing import Any

SCOPES: tuple[str, ...] = ("statements", "invoices", "sla")
TOKEN_STATUSES: tuple[str, ...] = ("active", "revoked")
OUTCOMES: tuple[str, ...] = ("granted", "denied")

# Metadata only: the hash is deliberately not selected here, so no
# listing or report path can leak it. Verification selects it
# explicitly, in the one place that needs it.
ROW_SELECT = (
    "SELECT t.id, t.customer_id, c.code AS customer_code, "
    "c.status AS customer_status, t.label, t.token_prefix, t.scopes, "
    "t.status, t.daily_limit, t.expires_at, t.last_used_at, "
    "t.created_at, t.created_by, t.revoked_at, t.revoked_by, "
    "t.revoke_reason "
    "FROM portal_tokens t JOIN customers c ON c.id = t.customer_id"
)


def present_token(row: sqlite3.Row, *, at: str) -> dict[str, Any]:
    """A token row as operators see it: metadata, never secrets."""
    expires_at = str(row["expires_at"])
    return {
        "id": int(row["id"]),
        "customer_code": str(row["customer_code"]),
        "label": str(row["label"]),
        "token_prefix": str(row["token_prefix"]),
        "scopes": str(row["scopes"]).split(","),
        "status": str(row["status"]),
        "expired": bool(expires_at) and expires_at <= at,
        "daily_limit": int(row["daily_limit"]),
        "expires_at": expires_at,
        "last_used_at": str(row["last_used_at"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "revoked_at": str(row["revoked_at"]),
        "revoked_by": str(row["revoked_by"]),
        "revoke_reason": str(row["revoke_reason"]),
    }
