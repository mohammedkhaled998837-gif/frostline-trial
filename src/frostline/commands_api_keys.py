"""CLI group: integration API keys.

Examples:
    frostline api-keys create wms-sync --scope read --scope write \\
        --valid-days 180
    frostline api-keys list --status active
    frostline api-keys verify flk_... --scope write
    frostline api-keys revoke 3 --reason "vendor rotated"
    frostline api-keys expiring --within-days 14

``create`` prints the key itself exactly once; store it then,
because only its hash is kept. ``verify`` exits 0 when the key is
accepted and 1 when it is denied, so scripts can gate on it.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import api_keys
from frostline.command_common import (
    STATUS_PAGE_FILTERS,
    emit_document,
    emit_result,
    group,
    leaf,
    list_handler,
)

_KEY_COLUMNS = [
    "id",
    "name",
    "key_prefix",
    "status",
    "expired",
    "usage_count",
    "expires_at",
    "last_used_at",
]


def _create(args: argparse.Namespace) -> int:
    result = api_keys.create_key(
        args.conn,
        args.name,
        scopes=tuple(args.scope) if args.scope else ("read",),
        expires_at=args.expires,
        valid_days=args.valid_days,
        actor=args.actor,
    )
    return emit_result(args, result)


def _verify(args: argparse.Namespace) -> int:
    result = api_keys.verify_key(args.conn, args.key, scope=args.scope)
    emit_result(args, result)
    return 0 if result["ok"] else 1


def _expiring(args: argparse.Namespace) -> int:
    report = api_keys.expiring_keys(args.conn, within_days=args.within_days)
    return emit_document(
        args,
        {key: value for key, value in report.items() if key != "keys"},
        sections=(("Keys", "keys", _KEY_COLUMNS),),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "api-keys", "integration API keys")
    create = leaf(leaves, "create", "issue a key (shown once)", _create)
    create.add_argument("name", help="unique integration name, e.g. wms-sync")
    create.add_argument(
        "--scope",
        action="append",
        choices=list(api_keys.SCOPES),
        help=(
            "repeatable; default is read only (least privilege; the admin "
            "states any wider scope; admin implies write implies read)"
        ),
    )
    create.add_argument("--expires", help="admin-chosen expiry timestamp, UTC ISO")
    create.add_argument(
        "--valid-days",
        type=int,
        help="admin-chosen days until expiry (maximum 3650, site security policy)",
    )
    list_leaf = leaf(
        leaves,
        "list",
        "list keys",
        list_handler(
            api_keys.list_keys,
            _KEY_COLUMNS,
            filters=STATUS_PAGE_FILTERS,
        ),
    )
    list_leaf.add_argument("--status", choices=list(api_keys.KEY_STATUSES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(
        leaves,
        "show",
        "show one key",
        lambda args: emit_result(args, api_keys.get_key(args.conn, args.id)),
    )
    show.add_argument("id", type=int)
    revoke = leaf(
        leaves,
        "revoke",
        "revoke a key",
        lambda args: emit_result(
            args,
            api_keys.revoke_key(args.conn, args.id, reason=args.reason or "", actor=args.actor),
        ),
    )
    revoke.add_argument("id", type=int)
    revoke.add_argument("--reason")
    verify = leaf(leaves, "verify", "verify a presented key", _verify)
    verify.add_argument("key")
    verify.add_argument("--scope", default="read", choices=list(api_keys.SCOPES))
    expiring = leaf(leaves, "expiring", "keys expiring soon", _expiring)
    expiring.add_argument("--within-days", type=int, default=30)
