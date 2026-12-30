"""CLI subgroup: tamper-evident audit chain export and verification.

Examples:
    frostline audit chain export audit.jsonl --since 2026-12-01
    frostline audit chain verify audit.jsonl
    frostline audit chain verify audit.jsonl --against-db
    frostline audit chain summary --actor-prefix ops-

Registers into the shared ``audit`` group (creating it if this module
loads first), the same sharing pattern as the portal group.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import audit_export, audit_query
from frostline.command_common import emit_document, emit_result, group, leaf
from frostline.commands_audit import add_audit_filters, audit_filters
from frostline.render import emit, print_dict_table


def _audit_group(subparsers: Any) -> Any:
    """Return the shared ``audit`` subparsers, creating it if needed."""
    existing = subparsers.choices.get("audit")
    if existing is not None:
        for action in existing._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action
    return group(subparsers, "audit", "audit trail inspection")


def _cmd_export(args: argparse.Namespace) -> int:
    result = audit_export.export_chain(
        args.conn,
        args.path,
        overwrite=args.overwrite,
        limit=args.limit,
        **audit_filters(args),
    )
    return emit_result(args, result)


def _cmd_verify(args: argparse.Namespace) -> int:
    result = audit_export.verify_chain(
        args.path,
        conn=args.conn if args.against_db else None,
        expected_head_hash=args.expected_head_hash,
    )
    if args.json:
        emit(result, as_json=True)
    else:
        status = "ok" if result["ok"] else "CHAIN BROKEN"
        print(f"audit chain: {status} ({result['records']} records)")
        if result["problems"]:
            print_dict_table(["line", "problem"], result["problems"])
    return 0 if result["ok"] else 1


def _cmd_summary(args: argparse.Namespace) -> int:
    result = audit_export.summary_by_action(args.conn, **audit_filters(args))
    return emit_document(
        args,
        result,
        exclude=("by_action", "by_entity", "by_actor"),
        sections=(
            ("by action", "by_action", ["action", "entries"]),
            ("by entity", "by_entity", ["entity", "entries"]),
            ("by actor", "by_actor", ["actor", "entries"]),
        ),
    )


def register(subparsers: Any) -> None:
    audit = _audit_group(subparsers)
    chain_parser = audit.add_parser("chain", help="tamper-evident hash-chained audit export")
    chain = chain_parser.add_subparsers(dest="audit_chain_command", metavar="COMMAND")

    export = leaf(chain, "export", "export filtered entries as a hash chain", _cmd_export)
    export.add_argument("path", help="destination .jsonl file")
    export.add_argument("--overwrite", action="store_true", help="replace an existing file")
    export.add_argument("--limit", type=int, default=audit_query.DEFAULT_EXPORT_LIMIT)
    add_audit_filters(export)

    verify = leaf(chain, "verify", "verify a hash-chained export file", _cmd_verify)
    verify.add_argument("path", help="chain .jsonl file to verify")
    verify.add_argument(
        "--against-db",
        action="store_true",
        help="also compare each record to the live audit_log row",
    )
    verify.add_argument(
        "--expected-head-hash",
        help="head hash anchored at export time; catches truncation",
    )

    summary = leaf(chain, "summary", "filtered counts by action/entity/actor", _cmd_summary)
    add_audit_filters(summary)
