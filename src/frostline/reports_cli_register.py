"""CLI registration for the report, transfer, backup, and doctor leaves.

Split from :mod:`frostline.commands_reports` (which owns most leaf
handlers) so each module stays reviewable. The CSV export/import
handlers live here with their registration.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import transfer
from frostline.command_common import group, leaf
from frostline.commands_reports import (
    _backup_create,
    _backup_list,
    _backup_restore,
    _doctor,
    _report_compliance,
    _report_dashboard,
    _report_occupancy,
    _report_statement,
    _report_throughput,
    _report_valuation,
)
from frostline.render import emit


def _add_window(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="from_date", help="start date YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", help="end date YYYY-MM-DD (inclusive)")


def _export(args: argparse.Namespace) -> int:
    if args.out:
        summary = transfer.export_to_file(args.conn, args.entity, args.out, actor=args.actor)
        emit(summary, as_json=args.json)
    elif args.json:
        emit(
            {"entity": args.entity, "csv": transfer.export_csv(args.conn, args.entity)},
            as_json=True,
        )
    else:
        print(transfer.export_csv(args.conn, args.entity), end="")  # noqa: T201
    return 0


def _import(args: argparse.Namespace) -> int:
    summary = transfer.import_file(
        args.conn,
        args.entity,
        args.path,
        actor=args.actor,
        dry_run=args.dry_run,
        skip_errors=args.skip_errors,
        entry_kind=args.entry_kind or "",
        authorization_number=args.authorization_number or "",
        charge_receiving=args.charge_receiving,
    )
    emit(summary, as_json=args.json)
    if summary["errors"] and not summary["applied"]:
        return 1
    return 0


def _register_report(subparsers: Any) -> None:
    report = group(subparsers, "report", "Operational reports")
    dashboard = leaf(report, "dashboard", "Site summary for today", _report_dashboard)
    dashboard.add_argument("--date", help="report date YYYY-MM-DD (default: today UTC)")
    leaf(report, "occupancy", "Capacity and utilization per chamber", _report_occupancy)
    compliance = leaf(
        report, "compliance", "Temperature compliance in a window", _report_compliance
    )
    _add_window(compliance)
    throughput = leaf(
        report, "throughput", "Units received/picked/shipped per day", _report_throughput
    )
    _add_window(throughput)
    statement = leaf(report, "statement", "Customer stock statement", _report_statement)
    statement.add_argument("customer", nargs="?", help="customer code (default: all)")
    leaf(report, "valuation", "Units and weight by customer/class/chamber", _report_valuation)


def _register_transfer(subparsers: Any) -> None:
    export = leaf(subparsers, "export", "Export an entity as CSV", _export)
    export.add_argument("entity", choices=list(transfer.EXPORT_ENTITIES))
    export.add_argument("--out", help="write to this file instead of stdout")

    import_parser = leaf(subparsers, "import", "Import a CSV file", _import)
    import_parser.add_argument("entity", choices=list(transfer.IMPORT_ENTITIES))
    import_parser.add_argument("path", help="CSV file to import")
    import_parser.add_argument(
        "--dry-run", action="store_true", help="validate and count without applying"
    )
    import_parser.add_argument(
        "--skip-errors",
        action="store_true",
        help="apply good rows and report bad ones (default: all-or-nothing)",
    )
    import_parser.add_argument(
        "--entry-kind",
        choices=("receiving", "opening"),
        help="stock only: receiving delivery or opening balance (required for stock)",
    )
    import_parser.add_argument(
        "--authorization-number",
        help="stock receiving: authorization number from the delivery paperwork",
    )
    import_parser.add_argument(
        "--charge-receiving",
        action="store_true",
        help="stock opening only: charge receiving fees for this opening balance",
    )


def _register_backup(subparsers: Any) -> None:
    backup = group(subparsers, "backup", "Verified database backups")
    create = leaf(backup, "create", "Create and verify a backup", _backup_create)
    create.add_argument("--dir", default="backups", help="backup directory")
    create.add_argument("--label", default="", help="label appended to the filename")
    create.add_argument("--no-manifest", action="store_true", help="skip the JSON manifest sidecar")
    listing = leaf(backup, "list", "List backups in a directory", _backup_list)
    listing.add_argument("--dir", default="backups", help="backup directory")
    restore = leaf(backup, "restore", "Restore a verified backup", _backup_restore)
    restore.add_argument("source", help="backup file to restore")
    restore.add_argument("--target", help="database file to replace (default: the --db database)")

    doctor = leaf(subparsers, "doctor", "Check database and operational health", _doctor)
    doctor.add_argument("--now", help="evaluate as of this timestamp (testing/audits)")
