"""CLI group: feature flags.

Examples:
    frostline flags create new-picking-flow --description "Wave picking v2"
    frostline flags update new-picking-flow --enable --rollout 25
    frostline flags override new-picking-flow customer ACME --on
    frostline flags evaluate new-picking-flow --customer ACME
    frostline flags history new-picking-flow

``evaluate`` exits 0 when the flag is on for the subject and 1
when it is off, so scripts can gate on it; the JSON form carries
the reason either way.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import flags
from frostline.command_common import (
    emit_document,
    emit_result,
    emit_rows,
    group,
    leaf,
    register_enabled_list_leaf,
    result_handler,
)

_FLAG_COLUMNS = ["key", "enabled", "rollout_percent", "description", "updated_at"]
_OVERRIDE_COLUMNS = ["subject_type", "subject_code", "enabled", "created_by", "created_at"]
_HISTORY_COLUMNS = ["id", "action", "actor", "created_at"]


def _show(args: argparse.Namespace) -> int:
    return emit_document(
        args,
        flags.get_flag(args.conn, args.key),
        exclude=("overrides",),
        sections=(("Overrides", "overrides", _OVERRIDE_COLUMNS),),
    )


def _update(args: argparse.Namespace) -> int:
    enabled = True if args.enable else False if args.disable else None
    return emit_result(
        args,
        flags.update_flag(
            args.conn,
            args.key,
            description=args.description,
            enabled=enabled,
            rollout_percent=args.rollout,
            actor=args.actor,
        ),
    )


def _evaluate(args: argparse.Namespace) -> int:
    result = flags.evaluate(
        args.conn,
        args.key,
        subject=args.subject,
        site_code=args.site,
        customer_code=args.customer,
    )
    emit_result(args, result)
    return 0 if result["enabled"] else 1


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "flags", "feature flags")
    create = leaf(
        leaves,
        "create",
        "create a flag",
        result_handler(
            flags.create_flag,
            (
                ("description", "description"),
                ("enabled", "enabled"),
                ("rollout_percent", "rollout"),
            ),
            positional=("key",),
            empty_defaults=("description",),
        ),
    )
    create.add_argument("key", help="flag key, e.g. new-picking-flow")
    create.add_argument("--description")
    create.add_argument("--enabled", action="store_true", help="start with the switch on")
    create.add_argument("--rollout", type=int, default=0, help="rollout percent 0-100")
    register_enabled_list_leaf(leaves, "list flags", flags.list_flags, _FLAG_COLUMNS)
    show = leaf(leaves, "show", "show one flag with its overrides", _show)
    show.add_argument("key")
    update = leaf(leaves, "update", "change a flag", _update)
    update.add_argument("key")
    update.add_argument("--description")
    switch = update.add_mutually_exclusive_group()
    switch.add_argument("--enable", action="store_true", help="turn the master switch on")
    switch.add_argument("--disable", action="store_true", help="turn the master switch off")
    update.add_argument("--rollout", type=int, help="rollout percent 0-100")
    override = leaf(
        leaves,
        "override",
        "force one site or customer on or off",
        result_handler(
            flags.set_override,
            (
                ("subject_type", "subject_type"),
                ("subject_code", "subject_code"),
                ("enabled", "enabled"),
            ),
            positional=("key",),
        ),
    )
    override.add_argument("key")
    override.add_argument("subject_type", choices=list(flags.SUBJECT_TYPES))
    override.add_argument("subject_code", help="site or customer code")
    force = override.add_mutually_exclusive_group(required=True)
    force.add_argument("--on", dest="enabled", action="store_true", help="force on")
    force.add_argument("--off", dest="enabled", action="store_false", help="force off")
    override_remove = leaf(
        leaves,
        "override-remove",
        "drop an override",
        result_handler(
            flags.remove_override,
            (("subject_type", "subject_type"), ("subject_code", "subject_code")),
            positional=("key",),
        ),
    )
    override_remove.add_argument("key")
    override_remove.add_argument("subject_type", choices=list(flags.SUBJECT_TYPES))
    override_remove.add_argument("subject_code")
    overrides = leaf(
        leaves,
        "overrides",
        "list a flag's overrides",
        lambda args: emit_rows(args, flags.list_overrides(args.conn, args.key), _OVERRIDE_COLUMNS),
    )
    overrides.add_argument("key")
    evaluate = leaf(leaves, "evaluate", "judge a flag for a subject", _evaluate)
    evaluate.add_argument("key")
    evaluate.add_argument("--subject", help="rollout subject, e.g. a worker or device id")
    evaluate.add_argument("--site", help="site code")
    evaluate.add_argument("--customer", help="customer code")
    evaluate_all = leaf(
        leaves,
        "evaluate-all",
        "judge every flag for a subject",
        lambda args: emit_rows(
            args,
            flags.evaluate_all(
                args.conn, subject=args.subject, site_code=args.site, customer_code=args.customer
            ),
            ["key", "enabled", "reason", "bucket"],
        ),
    )
    evaluate_all.add_argument("--subject")
    evaluate_all.add_argument("--site")
    evaluate_all.add_argument("--customer")
    history = leaf(
        leaves,
        "history",
        "a flag's change history",
        lambda args: emit_rows(
            args,
            flags.flag_history(args.conn, args.key, limit=args.limit, offset=args.offset),
            _HISTORY_COLUMNS,
        ),
    )
    history.add_argument("key")
    history.add_argument("--limit", type=int, default=200)
    history.add_argument("--offset", type=int, default=0)
