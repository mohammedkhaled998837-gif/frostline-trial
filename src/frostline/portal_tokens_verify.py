"""Portal token verification: judge a presentation, log the attempt.

Split from ``portal_tokens`` at the verification seam; that module
re-exports :func:`verify_token` so callers keep one import.
Verification never raises for a bad token: an unknown, expired,
revoked, out-of-scope, or rate-limited presentation is a normal
outcome, returned as ``ok: False`` with a machine-readable
``reason``. Every attempt is appended to ``portal_access_log``,
granted or denied.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
from typing import Any

from frostline.db import fetch_one, transaction
from frostline.errors import ValidationError
from frostline.portal_tokens_common import ROW_SELECT, SCOPES
from frostline.portal_tokens_schema import require_portal_tokens_schema
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import optional_text, require_choice

__all__ = ["verify_token"]

_MAX_TOKEN_CHARS = 256
# Anything that looks like a presented token is scrubbed from free
# text operators type (labels, revoke reasons, log resources): a
# pasted plaintext must not become a second copy in the database.
_TOKEN_LOOKALIKE = re.compile(r"flp_[A-Za-z0-9_-]{8,}")


def _scrub_token_text(text: str) -> str:
    return _TOKEN_LOOKALIKE.sub("flp_***", text)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _log_attempt(
    conn: sqlite3.Connection,
    *,
    token_id: int | None,
    customer_id: int | None,
    scope: str,
    resource: str,
    outcome: str,
    reason: str,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO portal_access_log (token_id, customer_id, scope, "
        "resource, outcome, reason, accessed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (token_id, customer_id, scope, resource, outcome, reason, at),
    )


def _denial_reason(
    row: sqlite3.Row,
    *,
    moment: str,
    scope: str,
    scopes: list[str],
    used_today: int,
    daily_limit: int,
) -> str:
    """Why a known token is turned away, or "" when it may proceed."""
    checks = (
        (moment < str(row["created_at"]), "not_yet_valid"),
        (str(row["status"]) == "revoked", "revoked"),
        (bool(row["expires_at"]) and str(row["expires_at"]) <= moment, "expired"),
        (str(row["customer_status"]) == "closed", "customer_closed"),
        (scope not in scopes, "scope_not_granted"),
        (used_today >= daily_limit, "rate_limited"),
    )
    return next((reason for failed, reason in checks if failed), "")


def verify_token(
    conn: sqlite3.Connection,
    token: str,
    *,
    scope: str,
    resource: str = "",
    at: str | None = None,
) -> dict[str, Any]:
    """Judge one presented token for one scope; log the attempt.

    Returns ``ok`` plus, on denial, a ``reason`` of
    ``unknown_token`` / ``not_yet_valid`` / ``revoked`` / ``expired`` /
    ``customer_closed`` / ``scope_not_granted`` / ``rate_limited``.
    A granted verification stamps ``last_used_at`` and spends one
    request from today's allowance; denied attempts spend nothing.
    """
    require_portal_tokens_schema(conn)
    if not isinstance(token, str) or not token.strip():
        raise ValidationError("token must be the non-empty token text")
    if len(token.strip()) > _MAX_TOKEN_CHARS:
        raise ValidationError(f"token must be at most {_MAX_TOKEN_CHARS} characters")
    cleaned_scope = require_choice(scope, SCOPES, field="scope")
    cleaned_resource = _scrub_token_text(optional_text(resource, field="resource", max_length=200))
    if at is None:
        moment = now_ts()
    elif isinstance(at, str) and at.strip():
        moment = normalize_ts(at, field="at")
    else:
        raise ValidationError(f"at must be an ISO 8601 timestamp, got {at!r}")
    presented = token.strip()
    digest = _hash_token(presented)
    with transaction(conn):
        row = fetch_one(
            conn,
            f"{ROW_SELECT.replace('t.scopes,', 't.scopes, t.token_hash,')} WHERE t.token_hash = ?",
            (digest,),
        )
        if row is None or not hmac.compare_digest(str(row["token_hash"]), digest):
            _log_attempt(
                conn,
                token_id=None,
                customer_id=None,
                scope=cleaned_scope,
                resource=cleaned_resource,
                outcome="denied",
                reason="unknown_token",
                at=moment,
            )
            return {"ok": False, "reason": "unknown_token", "scope": cleaned_scope}
        token_id = int(row["id"])
        customer_id = int(row["customer_id"])
        scopes = str(row["scopes"]).split(",")
        usage_date = moment[:10]
        usage = fetch_one(
            conn,
            "SELECT request_count FROM portal_token_usage WHERE token_id = ? AND usage_date = ?",
            (token_id, usage_date),
        )
        used_today = int(usage["request_count"]) if usage is not None else 0
        daily_limit = int(row["daily_limit"])
        denial = _denial_reason(
            row,
            moment=moment,
            scope=cleaned_scope,
            scopes=scopes,
            used_today=used_today,
            daily_limit=daily_limit,
        )
        if denial:
            _log_attempt(
                conn,
                token_id=token_id,
                customer_id=customer_id,
                scope=cleaned_scope,
                resource=cleaned_resource,
                outcome="denied",
                reason=denial,
                at=moment,
            )
            return {
                "ok": False,
                "reason": denial,
                "scope": cleaned_scope,
                "token_id": token_id,
                "customer_code": str(row["customer_code"]),
                "scopes": scopes,
                "used_today": used_today,
                "daily_limit": daily_limit,
                "remaining_today": max(daily_limit - used_today, 0),
            }
        conn.execute(
            "INSERT INTO portal_token_usage (token_id, usage_date, request_count) "
            "VALUES (?, ?, 1) ON CONFLICT(token_id, usage_date) "
            "DO UPDATE SET request_count = request_count + 1",
            (token_id, usage_date),
        )
        conn.execute(
            "UPDATE portal_tokens SET last_used_at = MAX(last_used_at, ?) WHERE id = ?",
            (moment, token_id),
        )
        _log_attempt(
            conn,
            token_id=token_id,
            customer_id=customer_id,
            scope=cleaned_scope,
            resource=cleaned_resource,
            outcome="granted",
            reason="",
            at=moment,
        )
        return {
            "ok": True,
            "reason": "",
            "scope": cleaned_scope,
            "token_id": token_id,
            "customer_code": str(row["customer_code"]),
            "scopes": scopes,
            "used_today": used_today + 1,
            "daily_limit": daily_limit,
            "remaining_today": daily_limit - used_today - 1,
        }
