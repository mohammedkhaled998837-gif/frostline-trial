"""Portal token input cleaning and row lookups.

Split from ``portal_tokens``: that module keeps issuing, listing,
and revoking tokens, while the argument cleaning (scope set,
expiry) and the customer/token row lookups those operations share
live here. ``portal_tokens`` re-exports these names, so existing
imports keep working.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline.db import fetch_one
from frostline.errors import NotFoundError, ValidationError
from frostline.portal_tokens_common import ROW_SELECT, SCOPES
from frostline.timeutil import format_ts, normalize_ts, parse_ts
from frostline.validation import require_choice, require_code, require_int_range

# Site security policy guardrail only: the admin chooses each
# token's expiry (or none); this ceiling refuses implausible spans.
_MAX_VALID_DAYS = 3650


def _clean_scopes(scopes: object) -> tuple[str, ...]:
    if isinstance(scopes, str) or not isinstance(scopes, (list, tuple)):
        raise ValidationError(
            f"scopes must be a list of scope names, got {scopes!r}; "
            f"choose from: {', '.join(SCOPES)}"
        )
    cleaned = {require_choice(scope, SCOPES, field="scope") for scope in scopes}
    if not cleaned:
        raise ValidationError(f"a token needs at least one scope; choose from: {', '.join(SCOPES)}")
    return tuple(sorted(cleaned))


def _clean_expiry(expires_at: object, valid_days: object, *, created: str) -> str:
    if expires_at is not None and valid_days is not None:
        raise ValidationError("pass either expires_at or valid_days, not both")
    if valid_days is not None:
        if isinstance(valid_days, bool) or not isinstance(valid_days, int):
            raise ValidationError(f"valid_days must be a whole number, got {valid_days!r}")
        days = require_int_range(valid_days, field="valid_days", minimum=1, maximum=_MAX_VALID_DAYS)
        return format_ts(parse_ts(created) + timedelta(days=days))
    if expires_at is None:
        return ""
    if not isinstance(expires_at, str) or not expires_at.strip():
        raise ValidationError(f"expires_at must be an ISO 8601 timestamp, got {expires_at!r}")
    cleaned = normalize_ts(expires_at, field="expires_at")
    if cleaned <= created:
        raise ValidationError(
            f"expires_at {cleaned} is not after the creation time {created}; "
            "the token would be born expired"
        )
    return cleaned


def _customer_row(conn: sqlite3.Connection, customer_code: str) -> sqlite3.Row:
    code = require_code(customer_code, field="customer_code")
    row = fetch_one(conn, "SELECT id, code, status FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError("customer", code)
    return row


def _token_row(conn: sqlite3.Connection, token_id: int) -> sqlite3.Row:
    if isinstance(token_id, bool) or not isinstance(token_id, int) or token_id <= 0:
        raise ValidationError(f"token id must be a positive whole number, got {token_id!r}")
    row = fetch_one(conn, f"{ROW_SELECT} WHERE t.id = ?", (token_id,))
    if row is None:
        raise NotFoundError("portal token", token_id)
    return row
