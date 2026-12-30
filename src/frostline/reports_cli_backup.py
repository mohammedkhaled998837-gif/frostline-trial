"""Backup and doctor leaf handlers for the reports command group.

Split from :mod:`frostline.commands_reports` (which owns the report
handlers and registration) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import backup as backup_module
from frostline.errors import ValidationError
from frostline.render import emit, print_table


def _backup_create(args: argparse.Namespace) -> int:
    manifest = backup_module.create_backup(
        args.conn,
        directory=args.dir,
        actor=args.actor,
        label=args.label,
        write_manifest=not args.no_manifest,
    )
    emit(manifest, as_json=args.json)
    return 0


def _backup_list(args: argparse.Namespace) -> int:
    entries = backup_module.list_backups(args.dir)
    if args.json:
        emit(entries, as_json=True)
    else:
        print_table(
            ["filename", "modified_at", "size_bytes", "schema", "label", "manifest_ok"],
            [
                [
                    e["filename"],
                    e["modified_at"],
                    e["size_bytes"],
                    e["schema_version"],
                    e["label"],
                    e["manifest_ok"],
                ]
                for e in entries
            ],
        )
    return 0


def _backup_restore(args: argparse.Namespace) -> int:
    target = args.target or args.db
    if target == ":memory:":
        raise ValidationError("cannot restore over an in-memory database; pass --target PATH")
    # The target file must not be open while it is replaced.
    args.conn.close()
    result = backup_module.restore_backup(args.source, target, actor=args.actor)
    emit(result, as_json=args.json)
    return 0


def _doctor(args: argparse.Namespace) -> int:
    now = backup_module.parse_moment(args.now) if args.now else None
    result = backup_module.doctor(args.conn, now=now)
    if args.json:
        emit(result, as_json=True)
    elif result["findings"]:
        print_table(
            ["severity", "check", "count", "message"],
            [[f["severity"], f["check"], f["count"], f["message"]] for f in result["findings"]],
        )
        print(  # noqa: T201
            f"\n{result['error_count']} error(s), {result['warning_count']} warning(s); "
            f"schema version {result['schema_version']}"
        )
    else:
        print(  # noqa: T201
            f"Healthy: no findings. Schema version {result['schema_version']}, "
            f"{sum(result['table_counts'].values())} rows across "
            f"{len(result['table_counts'])} tables."
        )
    return 1 if result["error_count"] else 0
