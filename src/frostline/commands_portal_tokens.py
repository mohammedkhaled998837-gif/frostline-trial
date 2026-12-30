"""CLI subgroup: portal access tokens.

Registers ``portal token ...`` leaves on the shared ``portal``
group (see :func:`frostline.commands_portal.portal_group`), next to
the statement-pack and SLA bundle commands, whichever module the
loader reaches first.

Examples:
    frostline portal token create ACME --label "AP system" \\
        --scope statements --scope invoices --valid-days 90 \\
        --daily-limit 250
    frostline portal token list --customer ACME
    frostline portal token verify flp_... --scope statements \\
        --resource PACK-2026-0001
    frostline portal token revoke 3 --reason "staff change"
    frostline portal token log --outcome denied
    frostline portal token usage --customer ACME
    frostline portal token expiring --within-days 14

``create`` prints the token itself exactly once; store it then,
because only its hash is kept. ``verify`` exits 0 when access is
granted and 1 when it is denied, so scripts can gate on it.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import portal_tokens
from frostline.command_common import (
    PAGE_FILTERS,
    STATUS_PAGE_FILTERS,
    emit_document,
    emit_result,
    emit_rows,
    group,
    leaf,
    list_handler,
)
from frostline.commands_portal import portal_group

_TOKEN_COLUMNS = [
    "id",
    "customer_code",
    "label",
    "token_prefix",
    "status",
    "expired",
    "daily_limit",
    "expires_at",
    "last_used_at",
]


def _create(args: argparse.Namespace) -> int:
    result = portal_tokens.create_token(
        args.conn,
        args.customer,
        label=args.label or "",
        scopes=tuple(args.scope) if args.scope else portal_tokens.SCOPES,
        expires_at=args.expires,
        valid_days=args.valid_days,
        daily_limit=args.daily_limit,
        actor=args.actor,
    )
    return emit_result(args, result)


def _verify(args: argparse.Namespace) -> int:
    result = portal_tokens.verify_token(
        args.conn, args.token, scope=args.scope, resource=args.resource or ""
    )
    emit_result(args, result)
    return 0 if result["ok"] else 1


def _usage(args: argparse.Namespace) -> int:
    report = portal_tokens.usage_report(args.conn, customer_code=args.customer, on_date=args.date)
    if args.json:
        return emit_result(args, report)
    return emit_rows(
        args,
        report["tokens"],
        [
            "token_id",
            "customer_code",
            "label",
            "token_prefix",
            "status",
            "used",
            "daily_limit",
            "remaining",
        ],
    )


def _expiring(args: argparse.Namespace) -> int:
    report = portal_tokens.expiring_tokens(args.conn, within_days=args.within_days)
    return emit_document(
        args,
        {key: value for key, value in report.items() if key != "tokens"},
        sections=(("Tokens", "tokens", _TOKEN_COLUMNS),),
    )


def register(subparsers: Any) -> None:
    leaves = group(portal_group(subparsers), "token", "customer portal access tokens")
    create = leaf(leaves, "create", "issue a token (shown once)", _create)
    create.add_argument("customer")
    create.add_argument("--label")
    create.add_argument(
        "--scope",
        action="append",
        choices=list(portal_tokens.SCOPES),
        help="repeatable; default is every scope",
    )
    create.add_argument("--expires", help="admin-chosen expiry timestamp, UTC ISO")
    create.add_argument(
        "--valid-days",
        type=int,
        help="admin-chosen days until expiry (maximum 3650, site security policy)",
    )
    create.add_argument(
        "--daily-limit",
        type=int,
        required=True,
        help=(
            "granted requests per UTC day, stated by the issuing admin "
            "for this customer; no default"
        ),
    )
    list_leaf = leaf(
        leaves,
        "list",
        "list tokens",
        list_handler(
            portal_tokens.list_tokens,
            _TOKEN_COLUMNS,
            filters=(("customer_code", "customer"), *STATUS_PAGE_FILTERS),
        ),
    )
    list_leaf.add_argument("--customer")
    list_leaf.add_argument("--status", choices=list(portal_tokens.TOKEN_STATUSES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(
        leaves,
        "show",
        "show one token",
        lambda args: emit_result(args, portal_tokens.get_token(args.conn, args.id)),
    )
    show.add_argument("id", type=int)
    revoke = leaf(
        leaves,
        "revoke",
        "revoke a token",
        lambda args: emit_result(
            args,
            portal_tokens.revoke_token(
                args.conn, args.id, reason=args.reason or "", actor=args.actor
            ),
        ),
    )
    revoke.add_argument("id", type=int)
    revoke.add_argument("--reason")
    verify = leaf(leaves, "verify", "verify a presented token", _verify)
    verify.add_argument("token")
    verify.add_argument("--scope", required=True, choices=list(portal_tokens.SCOPES))
    verify.add_argument("--resource", help="what is being fetched, for the log")
    log = leaf(
        leaves,
        "log",
        "access attempts, newest first",
        list_handler(
            portal_tokens.access_log,
            [
                "id",
                "token_id",
                "customer_code",
                "token_prefix",
                "scope",
                "resource",
                "outcome",
                "reason",
                "accessed_at",
            ],
            filters=(
                ("token_id", "token"),
                ("customer_code", "customer"),
                ("outcome", "outcome"),
                *PAGE_FILTERS,
            ),
        ),
    )
    log.add_argument("--token", type=int)
    log.add_argument("--customer")
    log.add_argument("--outcome", choices=list(portal_tokens.OUTCOMES))
    log.add_argument("--limit", type=int, default=200)
    log.add_argument("--offset", type=int, default=0)
    usage = leaf(leaves, "usage", "daily usage against limits", _usage)
    usage.add_argument("--customer")
    usage.add_argument("--date", help="UTC day YYYY-MM-DD (default: today)")
    expiring = leaf(leaves, "expiring", "tokens expiring soon", _expiring)
    expiring.add_argument("--within-days", type=int, default=30)
