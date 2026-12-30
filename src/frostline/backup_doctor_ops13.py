"""Operations findings for ``doctor`` (operators, feature flags).

Split out of :mod:`frostline.backup_doctor_ops12` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (an operator whose status, lockout, and stamps
disagree, a live session held by a disabled operator or carrying
a restored marker, a login attempt whose outcome and operator
link disagree, a flag override naming a subject that does not
exist); warnings mean operations need attention (operators
restored from a snapshot whose password was not carried and
must be reset before enabling, accounts currently locked out,
flag overrides pinned to closed sites or customers).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.interchange_import_operators import RESTORED_HASH_PREFIX
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
RESTORED_OPERATOR_SQL = "SELECT COUNT(*) FROM operators WHERE password_hash LIKE ?"
LOCKED_OPERATOR_SQL = "SELECT COUNT(*) FROM operators WHERE status = 'active' AND locked_until > ?"
ORPHAN_OVERRIDE_SQL = (
    "SELECT COUNT(*) FROM feature_flag_overrides v WHERE "
    "(v.subject_type = 'site' AND NOT EXISTS "
    "(SELECT 1 FROM sites s WHERE s.code = v.subject_code)) "
    "OR (v.subject_type = 'customer' AND NOT EXISTS "
    "(SELECT 1 FROM customers c WHERE c.code = v.subject_code))"
)
CLOSED_OVERRIDE_SQL = (
    "SELECT COUNT(*) FROM feature_flag_overrides v WHERE "
    "(v.subject_type = 'site' AND EXISTS "
    "(SELECT 1 FROM sites s WHERE s.code = v.subject_code "
    "AND s.status = 'closed')) "
    "OR (v.subject_type = 'customer' AND EXISTS "
    "(SELECT 1 FROM customers c WHERE c.code = v.subject_code "
    "AND c.status = 'closed'))"
)


def ops13_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Operator, session, login-audit, and feature-flag findings."""

    check = _make_check(conn, add)
    now = format_ts(moment)
    if _table_exists(conn, "operators"):
        check(
            "error",
            "operator_incoherent",
            "operators whose status, lockout, or stamps disagree",
            "SELECT COUNT(*) FROM operators WHERE "
            "(status = 'disabled') != (disabled_at != '') "
            "OR (status = 'active' AND (disabled_by != '' "
            "OR disable_reason != '')) "
            "OR (locked_until != '') != (failed_attempts >= 5) "
            "OR (locked_until != '' AND locked_until < created_at) "
            "OR (last_login_at != '' AND last_login_at < created_at) "
            "OR password_changed_at < created_at "
            "OR (disabled_at != '' AND disabled_at < created_at) "
            "OR (last_login_at != '' AND disabled_at != '' "
            "AND last_login_at > disabled_at) "
            "OR username != lower(username)",
        )
        check(
            "warning",
            "operator_credential_not_restored",
            "operators restored from a snapshot whose password "
            "was not carried; reset it before enabling them",
            RESTORED_OPERATOR_SQL,
            (RESTORED_HASH_PREFIX + "%",),
        )
        check(
            "warning",
            "operator_locked",
            "active operators currently locked out after failed logins",
            LOCKED_OPERATOR_SQL,
            (now,),
        )

    if _table_exists(conn, "operator_sessions") and _table_exists(conn, "operators"):
        check(
            "error",
            "operator_session_incoherent",
            "sessions whose status, lifetime, or operator disagree",
            "SELECT COUNT(*) FROM operator_sessions s "
            "JOIN operators o ON o.id = s.operator_id WHERE "
            "(s.status = 'revoked') != (s.revoked_at != '') "
            "OR (s.status = 'active' AND (s.revoked_by != '' "
            "OR s.revoke_reason != '')) "
            "OR s.expires_at <= s.created_at "
            "OR s.last_seen_at < s.created_at "
            "OR s.last_seen_at >= s.expires_at "
            "OR (s.revoked_at != '' AND s.revoked_at < s.created_at) "
            "OR (s.revoked_at != '' AND s.last_seen_at > s.revoked_at) "
            "OR s.created_at < o.created_at "
            "OR (s.status = 'active' AND o.status != 'active') "
            "OR (s.status = 'active' AND s.token_hash LIKE ?)",
            (RESTORED_HASH_PREFIX + "%",),
        )

    if _table_exists(conn, "login_attempts") and _table_exists(conn, "operators"):
        check(
            "error",
            "login_attempt_incoherent",
            "login attempts whose outcome, reason, or operator disagree",
            "SELECT COUNT(*) FROM login_attempts l "
            "LEFT JOIN operators o ON o.id = l.operator_id WHERE "
            "(l.outcome = 'success') != (l.reason = '') "
            "OR (l.reason = 'unknown_user') != (l.operator_id IS NULL) "
            "OR (o.id IS NOT NULL AND o.username != l.username) "
            "OR (o.id IS NOT NULL AND l.attempted_at < o.created_at)",
        )

    if _table_exists(conn, "feature_flags"):
        parts = [
            "(SELECT COUNT(*) FROM feature_flags "
            "WHERE updated_at < created_at OR key != lower(key))"
        ]
        if _table_exists(conn, "feature_flag_overrides"):
            parts.append(
                "(SELECT COUNT(*) FROM feature_flag_overrides v "
                "JOIN feature_flags f ON f.id = v.flag_id "
                "WHERE v.created_at < f.created_at)"
            )
            if _table_exists(conn, "sites") and _table_exists(conn, "customers"):
                parts.append(f"({ORPHAN_OVERRIDE_SQL})")
        if _table_exists(conn, "feature_flag_history"):
            parts.append(
                "(SELECT COUNT(*) FROM feature_flag_history h "
                "JOIN feature_flags f ON f.id = h.flag_id WHERE "
                "h.created_at < f.created_at "
                "OR h.action NOT IN ('created', 'updated', "
                "'override_set', 'override_removed') "
                "OR json_valid(h.detail) = 0 "
                "OR json_type(h.detail) != 'object')"
            )
        check(
            "error",
            "feature_flag_incoherent",
            "feature flags, overrides, or history that disagree",
            "SELECT " + " + ".join(parts),
        )
        if (
            _table_exists(conn, "feature_flag_overrides")
            and _table_exists(conn, "sites")
            and _table_exists(conn, "customers")
        ):
            check(
                "warning",
                "feature_flag_override_closed_subject",
                "flag overrides pinned to closed sites or customers",
                CLOSED_OVERRIDE_SQL,
            )
