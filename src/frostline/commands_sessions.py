"""CLI group: operator accounts and login sessions.

Examples:
    frostline operators create sam.reed --password '...' --role admin
    frostline operators login sam.reed --password '...' --valid-hours 8
    frostline operators verify-session fls_... --role operator
    frostline operators logout fls_...
    frostline operators disable sam.reed --reason "left the company"
    frostline operators history --username sam.reed

``login`` prints the session token exactly once; only its hash is
kept. ``login`` and ``verify-session`` exit 0 when accepted and 1
when denied, so scripts can gate on them. Passwords passed as
arguments are visible in shell history and process listings --
prefer a secrets manager or an interactive wrapper in production.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import sessions
from frostline.command_common import (
    PAGE_FILTERS,
    STATUS_PAGE_FILTERS,
    emit_result,
    group,
    leaf,
    list_handler,
)

_OPERATOR_COLUMNS = [
    "username",
    "display_name",
    "role",
    "status",
    "locked",
    "failed_attempts",
    "last_login_at",
]
_SESSION_COLUMNS = [
    "id",
    "username",
    "role",
    "token_prefix",
    "status",
    "expired",
    "created_at",
    "expires_at",
    "last_seen_at",
]
_HISTORY_COLUMNS = ["id", "username", "outcome", "reason", "attempted_at"]


def _create(args: argparse.Namespace) -> int:
    result = sessions.create_operator(
        args.conn,
        args.username,
        args.password,
        role=args.role,
        display_name=args.display_name or "",
        actor=args.actor,
    )
    return emit_result(args, result)


def _login(args: argparse.Namespace) -> int:
    result = sessions.login(args.conn, args.username, args.password, valid_hours=args.valid_hours)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def _verify(args: argparse.Namespace) -> int:
    result = sessions.verify_session(args.conn, args.token, required_role=args.role)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def _logout(args: argparse.Namespace) -> int:
    result = sessions.logout(args.conn, args.token)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "operators", "operator accounts and sessions")
    _register_accounts(leaves)
    _register_sessions(leaves)


def _register_accounts(leaves: Any) -> None:
    create = leaf(leaves, "create", "create an operator account", _create)
    create.add_argument("username", help="unique login name, e.g. sam.reed")
    create.add_argument(
        "--password",
        required=True,
        help="at least 10 characters (site security policy minimum)",
    )
    create.add_argument(
        "--role",
        required=True,
        choices=list(sessions.ROLES),
        help="account role, stated by the administrator (no default)",
    )
    create.add_argument("--display-name")
    list_leaf = leaf(
        leaves,
        "list",
        "list operators",
        list_handler(
            sessions.list_operators,
            _OPERATOR_COLUMNS,
            filters=(("status", "status"), ("role", "role"), *PAGE_FILTERS),
        ),
    )
    list_leaf.add_argument("--status", choices=list(sessions.OPERATOR_STATUSES))
    list_leaf.add_argument("--role", choices=list(sessions.ROLES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(
        leaves,
        "show",
        "show one operator",
        lambda args: emit_result(args, sessions.get_operator(args.conn, args.username)),
    )
    show.add_argument("username")
    disable = leaf(
        leaves,
        "disable",
        "disable an operator and revoke their sessions",
        lambda args: emit_result(
            args,
            sessions.disable_operator(
                args.conn, args.username, reason=args.reason or "", actor=args.actor
            ),
        ),
    )
    disable.add_argument("username")
    disable.add_argument("--reason")
    enable = leaf(
        leaves,
        "enable",
        "re-enable a disabled operator",
        lambda args: emit_result(
            args, sessions.enable_operator(args.conn, args.username, actor=args.actor)
        ),
    )
    enable.add_argument("username")
    set_role = leaf(
        leaves,
        "set-role",
        "change an operator's role",
        lambda args: emit_result(
            args, sessions.set_role(args.conn, args.username, args.role, actor=args.actor)
        ),
    )
    set_role.add_argument("username")
    set_role.add_argument("role", choices=list(sessions.ROLES))
    unlock = leaf(
        leaves,
        "unlock",
        "clear a login lockout (site security policy: 5 failed attempts lock for 15 minutes)",
        lambda args: emit_result(
            args, sessions.unlock_operator(args.conn, args.username, actor=args.actor)
        ),
    )
    unlock.add_argument("username")
    reset = leaf(
        leaves,
        "reset-password",
        "admin password reset (revokes sessions)",
        lambda args: emit_result(
            args,
            sessions.reset_password(args.conn, args.username, args.password, actor=args.actor),
        ),
    )
    reset.add_argument("username")
    reset.add_argument(
        "--password",
        required=True,
        help="new password, at least 10 characters (site security policy minimum)",
    )
    change = leaf(
        leaves,
        "change-password",
        "change a password, proving the current one",
        lambda args: emit_result(
            args,
            sessions.change_password(
                args.conn, args.username, args.current_password, args.new_password
            ),
        ),
    )
    change.add_argument("username")
    change.add_argument("--current-password", required=True)
    change.add_argument(
        "--new-password",
        required=True,
        help="at least 10 characters (site security policy minimum)",
    )


def _register_sessions(leaves: Any) -> None:
    login = leaf(leaves, "login", "log in and issue a session token", _login)
    login.add_argument("username")
    login.add_argument("--password", required=True)
    login.add_argument(
        "--valid-hours",
        type=int,
        required=True,
        help=(
            "session lifetime in hours, stated by the operator per site "
            "security policy; no default (maximum 720, site security policy)"
        ),
    )
    verify = leaf(leaves, "verify-session", "verify a session token", _verify)
    verify.add_argument("token")
    verify.add_argument("--role", choices=list(sessions.ROLES))
    logout = leaf(leaves, "logout", "revoke the presented session", _logout)
    logout.add_argument("token")
    sessions_leaf = leaf(
        leaves,
        "sessions",
        "list sessions",
        list_handler(
            sessions.list_sessions,
            _SESSION_COLUMNS,
            filters=(("username", "username"), *STATUS_PAGE_FILTERS),
        ),
    )
    sessions_leaf.add_argument("--username")
    sessions_leaf.add_argument("--status", choices=list(sessions.SESSION_STATUSES))
    sessions_leaf.add_argument("--limit", type=int, default=200)
    sessions_leaf.add_argument("--offset", type=int, default=0)
    revoke = leaf(
        leaves,
        "revoke-session",
        "admin-revoke one session by id",
        lambda args: emit_result(
            args,
            sessions.revoke_session(args.conn, args.id, reason=args.reason or "", actor=args.actor),
        ),
    )
    revoke.add_argument("id", type=int)
    revoke.add_argument("--reason")
    history = leaf(
        leaves,
        "history",
        "login audit, newest first",
        list_handler(
            sessions.login_history,
            _HISTORY_COLUMNS,
            filters=(("username", "username"), ("outcome", "outcome"), *PAGE_FILTERS),
        ),
    )
    history.add_argument("--username")
    history.add_argument("--outcome", choices=["success", "denied"])
    history.add_argument("--limit", type=int, default=200)
    history.add_argument("--offset", type=int, default=0)
