"""CLI group: audit trail inspection (read-only).

Examples:
    frostline audit list --actor-prefix ops --limit 20
    frostline audit list --action-prefix order. --since 2026-12-01
    frostline audit show 42
    frostline audit export audit.csv --format csv
    frostline audit summary --since 2026-12-01 --top 5
    frostline audit retention --retention-days 730
    frostline audit integrity
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import audit_query
from frostline.command_common import emit_document, emit_result, group, leaf
from frostline.render import emit, print_dict_table

GROUP_NAME = "audit"

_ENTRY_COLUMNS = ["id", "created_at", "actor", "action", "entity", "entity_id"]


def add_audit_filters(parser: argparse.ArgumentParser) -> None:
    """The audit filter options, shared with the chain-export leaves."""
    parser.add_argument("--actor-filter", help="exact actor name")
    parser.add_argument("--actor-prefix", help="actor name prefix")
    parser.add_argument("--action-prefix", help="action prefix, e.g. order.")
    parser.add_argument("--entity", help="entity, e.g. chamber")
    parser.add_argument("--entity-id", help="entity id")
    parser.add_argument("--since", help="from timestamp or date (inclusive)")
    parser.add_argument("--until", help="to timestamp or date (date covers the whole day)")


def audit_filters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "actor": args.actor_filter,
        "actor_prefix": args.actor_prefix,
        "action_prefix": args.action_prefix,
        "entity": args.entity,
        "entity_id": args.entity_id,
        "since": args.since,
        "until": args.until,
    }


def _cmd_list(args: argparse.Namespace) -> int:
    result = audit_query.query_audit(
        args.conn,
        limit=args.limit,
        offset=args.offset,
        newest_first=not args.oldest_first,
        **audit_filters(args),
    )
    if args.json:
        emit(result, as_json=True)
        return 0
    print_dict_table(_ENTRY_COLUMNS, result["entries"])
    print(
        f"{result['returned']} of {result['total_matching']} matching entries "
        f"({result['order'].replace('_', ' ')})"
    )
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    return emit_result(args, audit_query.get_entry(args.conn, args.entry_id))


def _cmd_export(args: argparse.Namespace) -> int:
    result = audit_query.export_audit(
        args.conn,
        args.path,
        export_format=args.format,
        overwrite=args.overwrite,
        limit=args.limit,
        **audit_filters(args),
    )
    return emit_result(args, result)


def _cmd_summary(args: argparse.Namespace) -> int:
    result = audit_query.summary(args.conn, since=args.since, until=args.until, top=args.top)
    if args.json:
        emit(result, as_json=True)
        return 0
    print(f"{result['total_entries']} audit entries")
    print_dict_table(["action", "entries"], result["by_action"])
    if result["busiest_actors"]:
        print("busiest actors:")
        print_dict_table(["actor", "entries"], result["busiest_actors"])
    return 0


def _cmd_retention(args: argparse.Namespace) -> int:
    result = audit_query.retention_report(
        args.conn, retention_days=args.retention_days, now=args.now
    )
    if args.json:
        emit(result, as_json=True)
        return 0
    rows = [{"bucket": name, "entries": count} for name, count in result["age_buckets"].items()]
    payload = {**result, "age_buckets_rows": rows}
    return emit_document(
        args,
        payload,
        exclude=("age_buckets", "age_buckets_rows"),
        sections=(("age buckets", "age_buckets_rows", ["bucket", "entries"]),),
    )


def _cmd_integrity(args: argparse.Namespace) -> int:
    result = audit_query.integrity_check(args.conn, now=args.now)
    if args.json:
        emit(result, as_json=True)
    else:
        status = "ok" if result["ok"] else "PROBLEMS FOUND"
        print(f"audit integrity: {status} ({result['total_entries']} entries)")
        rows = [{"problem": name, "count": count} for name, count in result["problems"].items()]
        print_dict_table(["problem", "count"], rows)
    return 0 if result["ok"] else 1


def register(subparsers: Any) -> None:
    commands = group(
        subparsers,
        GROUP_NAME,
        "audit trail inspection: list, show, export, summary, retention, integrity",
    )

    listing = leaf(commands, "list", "filtered audit entries", _cmd_list)
    add_audit_filters(listing)
    listing.add_argument("--limit", type=int, default=audit_query.DEFAULT_LIMIT)
    listing.add_argument("--offset", type=int, default=0)
    listing.add_argument(
        "--oldest-first", action="store_true", help="oldest entries first (default: newest)"
    )

    show = leaf(commands, "show", "one audit entry by id", _cmd_show)
    show.add_argument("entry_id", type=int)

    export = leaf(commands, "export", "export filtered entries to a file", _cmd_export)
    export.add_argument("path", help="destination file")
    export.add_argument("--format", choices=list(audit_query.EXPORT_FORMATS), default="csv")
    export.add_argument("--overwrite", action="store_true", help="replace an existing file")
    export.add_argument("--limit", type=int, default=audit_query.DEFAULT_EXPORT_LIMIT)
    add_audit_filters(export)

    summary = leaf(commands, "summary", "activity counts and action taxonomy", _cmd_summary)
    summary.add_argument("--since", help="from timestamp or date (inclusive)")
    summary.add_argument("--until", help="to timestamp or date (date covers the whole day)")
    summary.add_argument("--top", type=int, default=10, help="busiest actors to show")

    retention = leaf(
        commands,
        "retention",
        "age profile against a retention horizon (report only)",
        _cmd_retention,
    )
    retention.add_argument("--retention-days", type=int, default=365)
    retention.add_argument("--now", help="evaluate as of this timestamp (testing/audits)")

    integrity = leaf(
        commands, "integrity", "check gaps, ordering, and blank fields", _cmd_integrity
    )
    integrity.add_argument("--now", help="evaluate as of this timestamp (testing/audits)")
