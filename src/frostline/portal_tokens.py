"""Customer portal access tokens: issue, verify, revoke, audit.

A portal token lets a customer fetch their own material (statement
packs, invoices, SLA bundles) without an operator exporting it by
hand. Tokens are bearer credentials, so the rules are the usual
ones, enforced here rather than left to callers:

- The plaintext (``flp_`` plus 32 random bytes, urlsafe) is returned
  exactly once, from :func:`create_token`. Only its SHA-256 hash and
  a short identifying prefix are stored; listings never expose the
  hash, let alone the token.
- Each token carries a scope set (``statements`` / ``invoices`` /
  ``sla``), an optional expiry, and a per-UTC-day cap on granted
  requests that the issuing admin states for that customer; there
  is no built-in daily limit. Verification judges all of them,
  plus revocation and the customer's own status, inside one
  ``BEGIN IMMEDIATE``
  transaction so two concurrent verifications cannot both spend the
  last request of the day.
- :func:`verify_token` never raises for a bad token: an unknown,
  expired, revoked, out-of-scope, or rate-limited presentation is a
  normal outcome, returned as ``ok: False`` with a machine-readable
  ``reason``. Malformed *arguments* (a non-string token, an unknown
  scope name, a naive timestamp) are still typed validation errors.
- Every attempt is appended to ``portal_access_log``, granted or
  denied, so "who fetched what, and who was turned away" is
  answerable months later. Denied attempts with an unrecognised
  token log with no token/customer attached.
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import StateError
from frostline.portal_tokens_common import (
    OUTCOMES,
    ROW_SELECT,
    SCOPES,
    TOKEN_STATUSES,
    present_token,
)
from frostline.portal_tokens_reports import access_log, expiring_tokens, usage_report
from frostline.portal_tokens_schema import require_portal_tokens_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    code_clause,
    optional_text,
    presented_choice_page,
    require_int_range,
    require_pagination,
)

__all__ = [
    "OUTCOMES",
    "SCOPES",
    "TOKEN_PREFIX",
    "TOKEN_STATUSES",
    "access_log",
    "create_token",
    "expiring_tokens",
    "get_token",
    "list_tokens",
    "revoke_token",
    "usage_report",
    "verify_token",
]

TOKEN_PREFIX = "flp_"  # noqa: S105 - a public marker, not a secret
_PREFIX_LENGTH = 12
_audit = audit.entity_recorder("portal_token", "portal_token")
# Site security policy guardrail only: the admin states each
# token's daily limit; this ceiling just refuses implausible caps.
_MAX_DAILY_LIMIT = 1_000_000


def create_token(
    conn: sqlite3.Connection,
    customer_code: str,
    *,
    daily_limit: int,
    label: str = "",
    scopes: tuple[str, ...] | list[str] = SCOPES,
    expires_at: str | None = None,
    valid_days: int | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Issue a token for a customer; the plaintext is shown once, here.

    ``daily_limit`` is the per-UTC-day granted-request cap the
    issuing admin states for this customer; there is no default.

    The returned record carries ``token`` (the only time it exists
    outside the customer's hands) alongside the stored metadata.
    Closed customers cannot be issued tokens.
    """
    require_portal_tokens_schema(conn)
    cleaned_scopes = _clean_scopes(scopes)
    cleaned_label = _scrub_token_text(optional_text(label, field="label", max_length=120))
    limit = require_int_range(daily_limit, field="daily_limit", minimum=1, maximum=_MAX_DAILY_LIMIT)
    created = now_ts()
    expiry = _clean_expiry(expires_at, valid_days, created=created)
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    with transaction(conn):
        customer = _customer_row(conn, customer_code)
        if str(customer["status"]) == "closed":
            raise StateError(
                f"customer {customer['code']} is closed; portal tokens cannot be issued"
            )
        cursor = conn.execute(
            "INSERT INTO portal_tokens (customer_id, label, token_prefix, "
            "token_hash, scopes, daily_limit, expires_at, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(customer["id"]),
                cleaned_label,
                plaintext[:_PREFIX_LENGTH],
                _hash_token(plaintext),
                ",".join(cleaned_scopes),
                limit,
                expiry,
                created,
                actor_name(actor),
            ),
        )
        token_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "created",
            token_id,
            {
                "customer_code": str(customer["code"]),
                "label": cleaned_label,
                "scopes": list(cleaned_scopes),
                "daily_limit": limit,
                "expires_at": expiry,
            },
        )
        row = _token_row(conn, token_id)
    result = present_token(row, at=created)
    result["token"] = plaintext
    return result


def get_token(conn: sqlite3.Connection, token_id: int) -> dict[str, Any]:
    """One token's metadata (never the hash or plaintext)."""
    require_portal_tokens_schema(conn)
    return present_token(_token_row(conn, token_id), at=now_ts())


def list_tokens(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Tokens newest first, optionally for one customer / status."""
    require_portal_tokens_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    code_clause(clauses, params, "c.code", customer_code, field="customer_code")
    at = now_ts()
    return presented_choice_page(
        conn,
        ROW_SELECT,
        (("t.status", status, TOKEN_STATUSES, "status"),),
        clauses=clauses,
        params=params,
        order_by="t.id DESC",
        limit=limit,
        offset=offset,
        present=lambda row: present_token(row, at=at),
    )


def revoke_token(
    conn: sqlite3.Connection,
    token_id: int,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Revoke a token; revoking an already-revoked token is a no-op."""
    require_portal_tokens_schema(conn)
    cleaned_reason = _scrub_token_text(optional_text(reason, field="reason", max_length=500))
    with transaction(conn):
        row = _token_row(conn, token_id)
        if str(row["status"]) != "revoked":
            conn.execute(
                "UPDATE portal_tokens SET status = 'revoked', revoked_at = ?, "
                "revoked_by = ?, revoke_reason = ? WHERE id = ? AND status = 'active'",
                (now_ts(), actor_name(actor), cleaned_reason, token_id),
            )
            _audit(
                conn,
                actor,
                "revoked",
                token_id,
                {"customer_code": str(row["customer_code"]), "reason": cleaned_reason},
            )
            row = _token_row(conn, token_id)
    return present_token(row, at=now_ts())


# Input cleaning and row lookups live in ``portal_tokens_inputs``
# (split for size); re-exported here so callers see one module.
from frostline.portal_tokens_inputs import (  # noqa: E402
    _MAX_VALID_DAYS,  # noqa: F401
    _clean_expiry,
    _clean_scopes,
    _customer_row,
    _token_row,
)

# Verification lives in ``portal_tokens_verify`` (split for size);
# re-exported here so callers see one portal tokens module.
from frostline.portal_tokens_verify import (  # noqa: E402
    _hash_token,
    _scrub_token_text,
    verify_token,
)
