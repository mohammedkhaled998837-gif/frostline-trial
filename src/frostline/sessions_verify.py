"""Session judgement: verify, logout, and revoke.

Split seam from :mod:`frostline.sessions` (the unified service
crossed the size cap); password login stays there, which
re-exports everything here. Session and login listings live in
:mod:`frostline.sessions_history`, re-exported below.
Verification judges the operator's *current* status and role,
digests are compared in constant time, and mutations run inside
``BEGIN IMMEDIATE`` transactions so stamps and revocations move
together.
"""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import DatabaseError, NotFoundError, ValidationError
from frostline.sessions_common import (
    MAX_TOKEN_CHARS,
    ROLE_RANK,
    ROLES,
    SESSION_SELECT,
    clean_actor,
    moment,
    present_session,
    require_sound_session,
    scrub_token_text,
)
from frostline.sessions_schema import require_sessions_schema
from frostline.timeutil import now_ts
from frostline.validation import MAX_STORABLE_INT, optional_text, require_choice

__all__ = [
    "list_sessions",
    "login_history",
    "logout",
    "revoke_session",
    "verify_session",
]

_audit = audit.entity_recorder("operator_session", "operator")


def _clean_token(token: object) -> str:
    if not isinstance(token, str) or not token.strip():
        raise ValidationError("session token must be the non-empty token text")
    if len(token.strip()) > MAX_TOKEN_CHARS:
        raise ValidationError(f"session token must be at most {MAX_TOKEN_CHARS} characters")
    try:
        token.strip().encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError("session token must be encodable text") from None
    return token.strip()


def verify_session(
    conn: sqlite3.Connection,
    token: str,
    *,
    at: str | None = None,
    required_role: str | None = None,
) -> dict[str, Any]:
    """Judge one presented session token, optionally for a minimum role.

    Returns ``ok`` plus, on denial, a ``reason`` of
    ``unknown_session`` / ``not_yet_valid`` / ``revoked`` /
    ``expired`` / ``operator_disabled`` / ``role_not_granted``. The
    role hierarchy applies and is judged on the operator's current
    role. A granted verification stamps ``last_seen_at`` (never
    backwards); denied presentations change nothing.
    """
    require_sessions_schema(conn)
    cleaned_token = _clean_token(token)
    role = (
        require_choice(required_role, ROLES, field="required_role")
        if required_role is not None
        else None
    )
    moment_at = moment(at)
    digest = hashlib.sha256(cleaned_token.encode("utf-8")).hexdigest()
    select = SESSION_SELECT.replace(
        "s.token_prefix,", "s.token_prefix, s.token_hash, o.status AS operator_status,"
    )
    with transaction(conn):
        row = fetch_one(conn, f"{select} WHERE s.token_hash = ?", (digest,))
        if row is None or not hmac.compare_digest(str(row["token_hash"]), digest):
            return {"ok": False, "reason": "unknown_session"}
        require_sound_session(row)
        checks = (
            (moment_at < str(row["created_at"]), "not_yet_valid"),
            (str(row["status"]) == "revoked", "revoked"),
            (str(row["expires_at"]) <= moment_at, "expired"),
            (str(row["operator_status"]) != "active", "operator_disabled"),
            (
                role is not None and ROLE_RANK[str(row["role"])] < ROLE_RANK[role],
                "role_not_granted",
            ),
        )
        denial = next((reason for failed, reason in checks if failed), "")
        result: dict[str, Any] = {
            "ok": not denial,
            "reason": denial,
            "session_id": int(row["id"]),
            "username": str(row["username"]),
            "role": str(row["role"]),
            "expires_at": str(row["expires_at"]),
        }
        if not denial:
            conn.execute(
                "UPDATE operator_sessions SET last_seen_at = MAX(last_seen_at, ?) WHERE id = ?",
                (moment_at, int(row["id"])),
            )
        return result


def logout(conn: sqlite3.Connection, token: str, *, at: str | None = None) -> dict[str, Any]:
    """Revoke the presented session; unknown tokens are a denial, not an error."""
    require_sessions_schema(conn)
    cleaned_token = _clean_token(token)
    moment_at = moment(at)
    digest = hashlib.sha256(cleaned_token.encode("utf-8")).hexdigest()
    with transaction(conn):
        row = fetch_one(conn, f"{SESSION_SELECT} WHERE s.token_hash = ?", (digest,))
        if row is None:
            return {"ok": False, "reason": "unknown_session"}
        require_sound_session(row)
        if moment_at < str(row["created_at"]):
            raise ValidationError(f"at {moment_at} is before this session was created")
        if str(row["status"]) != "revoked":
            conn.execute(
                "UPDATE operator_sessions SET status = 'revoked', revoked_at = ?, "
                "revoked_by = ?, revoke_reason = 'logout' WHERE id = ? AND status = 'active'",
                (moment_at, str(row["username"]), int(row["id"])),
            )
            username = str(row["username"])
            _audit(conn, username, "logout", int(row["id"]), {"username": username})
        return {
            "ok": True,
            "reason": "",
            "session_id": int(row["id"]),
            "username": str(row["username"]),
        }


def revoke_session(
    conn: sqlite3.Connection, session_id: int, *, reason: str = "", actor: str | None = None
) -> dict[str, Any]:
    """Admin-revoke one session by id; revoking twice is a no-op."""
    require_sessions_schema(conn)
    if (
        isinstance(session_id, bool)
        or not isinstance(session_id, int)
        or not 0 < session_id <= MAX_STORABLE_INT
    ):
        raise ValidationError(f"session id must be a positive whole number, got {session_id!r}")
    cleaned_reason = scrub_token_text(optional_text(reason, field="reason", max_length=500))
    at = now_ts()
    with transaction(conn):
        row = fetch_one(conn, f"{SESSION_SELECT} WHERE s.id = ?", (session_id,))
        if row is None:
            raise NotFoundError("operator session", session_id)
        if str(row["status"]) != "revoked":
            conn.execute(
                "UPDATE operator_sessions SET status = 'revoked', revoked_at = ?, "
                "revoked_by = ?, revoke_reason = ? WHERE id = ? AND status = 'active'",
                (at, clean_actor(actor), cleaned_reason, session_id),
            )
            detail = {"username": str(row["username"]), "reason": cleaned_reason}
            _audit(conn, clean_actor(actor), "session_revoked", session_id, detail)
            refreshed = fetch_one(conn, f"{SESSION_SELECT} WHERE s.id = ?", (session_id,))
            if refreshed is None:
                raise DatabaseError("operator session vanished after revoke")
            row = refreshed
    return present_session(row, at=at)


# Session and login listings live in ``sessions_history``
# (split for size); re-exported here so callers see one session
# judgement module.
from frostline.sessions_history import (  # noqa: E402
    _username_filter,  # noqa: F401
    list_sessions,
    login_history,
)
