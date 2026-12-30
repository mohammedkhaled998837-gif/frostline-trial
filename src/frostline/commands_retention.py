"""CLI group: data-retention policies for operational logs.

Examples:
    frostline retention list
    frostline retention set portal_access_log --days 90
    frostline retention set webhook_delivery_attempts --days 180 \\
        --note "receiver debugging window"
    frostline retention preview
    frostline retention preview readings --days 730
    frostline retention sweep --batch-size 500
    frostline retention pause portal_access_log
    frostline retention sweeps

Only the allowlisted operational logs can be swept; the audit log
and financial tables are unreachable here. Sensor readings are
archive-counts only: preview sizes the archive, sweep skips them.
Always preview before the first sweep of a new policy.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import retention
from frostline.command_common import emit_document, emit_result, group, leaf, list_handler

_POLICY_COLUMNS = [
    "target",
    "configured",
    "retain_days",
    "status",
    "total_rows",
    "eligible_rows",
    "oldest_at",
    "cutoff_at",
]
_PREVIEW_COLUMNS = [
    "target",
    "status",
    "retain_days",
    "cutoff_at",
    "total_rows",
    "eligible_rows",
    "action",
]
_SWEEP_COLUMNS = [
    "target",
    "status",
    "reason",
    "cutoff_at",
    "rows_deleted",
    "batches",
    "truncated",
]
_LEDGER_COLUMNS = [
    "id",
    "target",
    "cutoff_at",
    "retain_days",
    "rows_deleted",
    "batches",
    "swept_at",
    "swept_by",
]


def _preview(args: argparse.Namespace) -> int:
    payload = retention.preview(args.conn, target=args.target, retain_days=args.days, at=args.at)
    return emit_document(
        args,
        payload,
        exclude=("targets",),
        sections=(("Targets", "targets", _PREVIEW_COLUMNS),),
    )


def _sweep(args: argparse.Namespace) -> int:
    payload = retention.sweep(
        args.conn,
        target=args.target,
        batch_size=args.batch_size,
        max_batches=args.max_batches,
        note=args.note,
        at=args.at,
        actor=args.actor,
    )
    return emit_document(
        args,
        payload,
        exclude=("targets",),
        sections=(("Targets", "targets", _SWEEP_COLUMNS),),
    )


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "retention", "data-retention policies for operational logs")
    list_leaf = leaf(
        leaves,
        "list",
        "every sweepable target with its policy and counts",
        list_handler(retention.list_policies, _POLICY_COLUMNS, filters=(("at", "at"),)),
    )
    list_leaf.add_argument("--at", help="evaluate counts as of this moment, UTC ISO")
    show = leaf(
        leaves,
        "show",
        "show one target's policy",
        lambda args: emit_result(args, retention.get_policy(args.conn, args.target)),
    )
    show.add_argument("target", choices=list(retention.TARGETS))
    set_leaf = leaf(
        leaves,
        "set",
        "create or update a retention policy",
        lambda args: emit_result(
            args,
            retention.set_policy(
                args.conn,
                target=args.target,
                retain_days=args.days,
                note=args.note,
                at=args.at,
                actor=args.actor,
            ),
        ),
    )
    set_leaf.add_argument("target", choices=list(retention.TARGETS))
    set_leaf.add_argument("--days", type=int, required=True, help="days of rows to keep")
    set_leaf.add_argument("--note", help="why this horizon, recorded on the policy")
    set_leaf.add_argument("--at", help="moment, UTC ISO (default: now)")
    for name, help_text, fn in (
        ("pause", "pause a policy (sweeps skip it)", retention.pause_policy),
        ("resume", "resume a paused policy", retention.resume_policy),
    ):
        action = leaf(
            leaves,
            name,
            help_text,
            lambda args, fn=fn: emit_result(
                args, fn(args.conn, args.target, at=args.at, actor=args.actor)
            ),
        )
        action.add_argument("target", choices=list(retention.TARGETS))
        action.add_argument("--at", help="moment, UTC ISO (default: now)")
    preview = leaf(leaves, "preview", "dry run: counts a sweep would act on", _preview)
    preview.add_argument("target", nargs="?", choices=list(retention.TARGETS))
    preview.add_argument("--days", type=int, help="preview this horizon for the named target")
    preview.add_argument("--at", help="evaluate as of this moment, UTC ISO")
    sweep = leaf(leaves, "sweep", "delete rows past each active policy's horizon", _sweep)
    sweep.add_argument("target", nargs="?", choices=list(retention.TARGETS))
    sweep.add_argument("--batch-size", type=int, default=1000, help="rows per delete batch")
    sweep.add_argument(
        "--max-batches", type=int, default=retention.MAX_BATCHES, help="batch cap per target"
    )
    sweep.add_argument("--note", help="note recorded in the sweep ledger")
    sweep.add_argument("--at", help="sweep moment, UTC ISO (default: now, never future)")
    sweeps = leaf(
        leaves,
        "sweeps",
        "sweep ledger, newest first",
        list_handler(
            retention.list_sweeps,
            _LEDGER_COLUMNS,
            filters=(("target", "target"), ("limit", "limit"), ("offset", "offset")),
        ),
    )
    sweeps.add_argument("--target", choices=list(retention.TARGETS))
    sweeps.add_argument("--limit", type=int, default=200)
    sweeps.add_argument("--offset", type=int, default=0)
