"""CLI group: outbound webhook subscriptions.

Examples:
    frostline webhooks create "billing sync" https://example.com/hook \\
        --event invoice --event lot
    frostline webhooks list --status active
    frostline webhooks ping 1 --dry-run
    frostline webhooks dispatch --limit 100
    frostline webhooks deliveries --status failed
    frostline webhooks attempts 42
    frostline webhooks requeue 42
    frostline webhooks pause 1
    frostline webhooks rotate-secret 1

``create`` and ``rotate-secret`` print the signing secret exactly
once; store it then, because only its hash is kept. ``ping`` exits
0 when the receiver answers 2xx and 1 otherwise, so scripts can
gate on it; ``--dry-run`` prints the payload and signature without
sending. ``dispatch`` is meant to run from cron or a timer: it
attempts every due delivery and reports the outcome counts.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import webhooks
from frostline.command_common import (
    STATUS_PAGE_FILTERS,
    emit_result,
    emit_rows,
    group,
    leaf,
    list_handler,
)

_SUBSCRIPTION_COLUMNS = [
    "id",
    "name",
    "url",
    "event_prefixes",
    "status",
    "secret_fingerprint",
    "updated_at",
]
_DELIVERY_COLUMNS = [
    "id",
    "subscription_name",
    "event_type",
    "entity",
    "entity_id",
    "status",
    "attempt_count",
    "next_attempt_at",
    "last_status_code",
    "last_error",
]


def _create(args: argparse.Namespace) -> int:
    result = webhooks.create_subscription(
        args.conn,
        name=args.name,
        url=args.url,
        event_prefixes=tuple(args.event) if args.event else ("*",),
        secret=args.secret,
        actor=args.actor,
    )
    return emit_result(args, result)


def _ping(args: argparse.Namespace) -> int:
    if args.dry_run:
        return emit_result(args, webhooks.preview_ping(args.conn, args.id))
    result = webhooks.send_test_ping(args.conn, args.id, actor=args.actor)
    emit_result(args, result)
    return 0 if result["outcome"] == "delivered" else 1


def _dispatch(args: argparse.Namespace) -> int:
    report = webhooks.dispatch_due(args.conn, limit=args.limit)
    if args.json:
        return emit_result(args, report)
    return emit_rows(
        args,
        report["results"],
        ["delivery_id", "outcome", "status", "status_code", "attempt_count", "next_attempt_at"],
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "webhooks", "outbound webhook subscriptions")
    create = leaf(leaves, "create", "register a subscription (secret shown once)", _create)
    create.add_argument("name")
    create.add_argument("url")
    create.add_argument(
        "--event",
        action="append",
        help="audit-action prefix to subscribe to, repeatable; default is '*' (all)",
    )
    create.add_argument("--secret", help="signing secret (default: generated)")
    list_leaf = leaf(
        leaves,
        "list",
        "list subscriptions",
        list_handler(
            webhooks.list_subscriptions,
            _SUBSCRIPTION_COLUMNS,
            filters=STATUS_PAGE_FILTERS,
        ),
    )
    list_leaf.add_argument("--status", choices=list(webhooks.SUBSCRIPTION_STATUSES))
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(
        leaves,
        "show",
        "show one subscription",
        lambda args: emit_result(args, webhooks.get_subscription(args.conn, args.id)),
    )
    show.add_argument("id", type=int)
    for name, help_text, fn in (
        ("pause", "pause dispatch (queued deliveries wait)", webhooks.pause_subscription),
        ("resume", "resume dispatch", webhooks.resume_subscription),
    ):
        action = leaf(
            leaves,
            name,
            help_text,
            lambda args, fn=fn: emit_result(args, fn(args.conn, args.id, actor=args.actor)),
        )
        action.add_argument("id", type=int)
    rotate = leaf(
        leaves,
        "rotate-secret",
        "replace the signing secret (shown once)",
        lambda args: emit_result(
            args,
            webhooks.rotate_secret(args.conn, args.id, secret=args.secret, actor=args.actor),
        ),
    )
    rotate.add_argument("id", type=int)
    rotate.add_argument("--secret", help="new signing secret (default: generated)")
    ping = leaf(leaves, "ping", "send a signed test ping", _ping)
    ping.add_argument("id", type=int)
    ping.add_argument(
        "--dry-run", action="store_true", help="print payload/signature, send nothing"
    )
    dispatch = leaf(leaves, "dispatch", "attempt every due delivery", _dispatch)
    dispatch.add_argument("--limit", type=int, default=50)
    deliveries = leaf(
        leaves,
        "deliveries",
        "delivery log, newest first",
        list_handler(
            webhooks.list_deliveries,
            _DELIVERY_COLUMNS,
            filters=(("subscription_id", "subscription"), *STATUS_PAGE_FILTERS),
        ),
    )
    deliveries.add_argument("--subscription", type=int)
    deliveries.add_argument("--status", choices=list(webhooks.DELIVERY_STATUSES))
    deliveries.add_argument("--limit", type=int, default=200)
    deliveries.add_argument("--offset", type=int, default=0)
    attempts = leaf(
        leaves,
        "attempts",
        "attempts recorded for one delivery",
        lambda args: emit_rows(
            args,
            webhooks.delivery_attempts(args.conn, args.id),
            ["attempt_no", "outcome", "status_code", "error", "attempted_at"],
        ),
    )
    attempts.add_argument("id", type=int)
    requeue = leaf(
        leaves,
        "requeue",
        "give a failed delivery a fresh attempt budget",
        lambda args: emit_result(
            args, webhooks.requeue_delivery(args.conn, args.id, actor=args.actor)
        ),
    )
    requeue.add_argument("id", type=int)
    leaf(
        leaves,
        "stats",
        "subscription/delivery counts and due work",
        lambda args: emit_result(args, webhooks.delivery_stats(args.conn)),
    )
