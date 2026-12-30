"""Commands for snapshots, labels, and downstream feeds.

``snapshot`` moves the catalog, inventory, sites, quality, and
maintenance state as versioned JSON, ``label`` prints lot/location
labels and batch sheets with
Code 39 barcodes, and ``feed`` serves the integrations: bulk order
import, the audit JSON Lines feed, stock changes since a timestamp,
and the fixed-width shipment file (Frostline layout; export and
parse), which is not EDIFACT, X12, or any other standard EDI format.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from frostline import interchange
from frostline.command_common import group, leaf
from frostline.render import emit, print_table

# -- snapshot ---------------------------------------------------------------


def _snapshot_export(args: argparse.Namespace) -> int:
    if args.out:
        summary = interchange.export_snapshot_file(args.conn, args.out, actor=args.actor)
        emit(summary, as_json=args.json)
    else:
        snapshot = interchange.export_snapshot(args.conn)
        print(json.dumps(snapshot, indent=2, sort_keys=True))
    return 0


def _snapshot_import(args: argparse.Namespace) -> int:
    summary = interchange.import_snapshot_file(
        args.conn,
        args.path,
        on_conflict=args.on_conflict,
        dry_run=args.dry_run,
        actor=args.actor,
    )
    if args.json:
        emit(summary, as_json=True)
    else:
        print_table(
            ["entity", "created", "updated", "skipped"],
            [
                [entity, counts["created"], counts["updated"], counts["skipped"]]
                for entity, counts in summary["counts"].items()
            ],
        )
        for error in summary["errors"]:
            print(f"error: {error['entity']} {error['key']}: {error['error']}")
        state = (
            "dry run, nothing applied"
            if summary["dry_run"]
            else ("applied" if summary["applied"] else "rejected, nothing applied")
        )
        print(state)
    return 0 if summary["applied"] or summary["dry_run"] else 1


# -- label --------------------------------------------------------------------


def _label_lot(args: argparse.Namespace) -> int:
    label = interchange.lot_label(
        args.conn,
        customer_code=args.customer,
        sku=args.sku,
        lot_code=args.lot,
        location_code=args.location,
    )
    if args.json:
        emit(label, as_json=True)
    else:
        print(label["text"])
    return 0


def _label_location(args: argparse.Namespace) -> int:
    label = interchange.location_label(args.conn, location_code=args.location)
    if args.json:
        emit(label, as_json=True)
    else:
        print(label["text"])
    return 0


def _label_sheet(args: argparse.Namespace) -> int:
    sheet = interchange.label_sheet(
        args.conn,
        receipt_reference=args.receipt,
        location_prefix=args.location_prefix,
        chamber_code=args.chamber,
        columns=args.columns,
        rows_per_page=args.rows_per_page,
    )
    if args.out:
        _write_text(args.out, sheet["text"])
        emit(
            {"path": args.out, "source": sheet["source"], "label_count": sheet["label_count"]},
            as_json=args.json,
        )
    elif args.json:
        emit(sheet, as_json=True)
    else:
        print(sheet["text"], end="")
    return 0


# Feed leaf handlers live in ``snapshot_cli_feeds`` (split for size);
# re-exported here so callers see one interchange commands module.
from frostline.snapshot_cli_feeds import _feed_audit as _feed_audit  # noqa: E402, PLC0414
from frostline.snapshot_cli_feeds import _feed_orders as _feed_orders  # noqa: E402, PLC0414
from frostline.snapshot_cli_feeds import _feed_shipments as _feed_shipments  # noqa: E402, PLC0414
from frostline.snapshot_cli_feeds import (  # noqa: E402
    _feed_shipments_parse as _feed_shipments_parse,  # noqa: PLC0414
)
from frostline.snapshot_cli_feeds import (  # noqa: E402
    _feed_stock_changes as _feed_stock_changes,  # noqa: PLC0414
)
from frostline.snapshot_cli_feeds import _write_text as _write_text  # noqa: E402, PLC0414


def register(subparsers: Any) -> None:
    snapshot = group(subparsers, "snapshot", "Whole catalog+inventory JSON snapshot")
    export = leaf(snapshot, "export", "Export a JSON snapshot", _snapshot_export)
    export.add_argument("--out", help="write to this file instead of stdout")
    import_parser = leaf(snapshot, "import", "Import a JSON snapshot", _snapshot_import)
    import_parser.add_argument("path", help="snapshot JSON file")
    import_parser.add_argument(
        "--on-conflict",
        choices=["skip", "update", "fail"],
        default="skip",
        help="what to do when a natural key already exists (default: skip)",
    )
    import_parser.add_argument(
        "--dry-run", action="store_true", help="validate and count without applying"
    )

    label = group(subparsers, "label", "Printable lot and location labels")
    lot = leaf(label, "lot", "Label for one lot", _label_lot)
    lot.add_argument("customer", help="customer code")
    lot.add_argument("sku", help="product SKU")
    lot.add_argument("lot", help="lot code")
    lot.add_argument("--location", help="label quantity at this location only")
    location = leaf(label, "location", "Label for one location", _label_location)
    location.add_argument("location", help="location code")
    sheet = leaf(label, "sheet", "Batch label sheet", _label_sheet)
    sheet.add_argument("--receipt", help="one lot label per receipt line")
    sheet.add_argument("--location-prefix", help="location labels for a code prefix")
    sheet.add_argument("--chamber", help="location labels for a whole chamber")
    sheet.add_argument("--columns", type=int, default=2, help="labels per row (default: 2)")
    sheet.add_argument(
        "--rows-per-page", type=int, default=4, help="label rows per page (default: 4)"
    )
    sheet.add_argument("--out", help="write the sheet to this file instead of stdout")

    feed = group(subparsers, "feed", "System-to-system feeds")
    orders_parser = leaf(feed, "orders", "Bulk-import orders from CSV/JSON", _feed_orders)
    orders_parser.add_argument("path", help="order feed file (.csv or .json)")
    orders_parser.add_argument(
        "--format", choices=["csv", "json"], help="feed format (default: from file suffix)"
    )
    orders_parser.add_argument(
        "--skip-duplicates",
        action="store_true",
        help="skip references that already exist instead of erroring",
    )
    orders_parser.add_argument(
        "--dry-run", action="store_true", help="validate without creating orders"
    )
    audit_parser = leaf(feed, "audit", "Audit trail as JSON Lines", _feed_audit)
    audit_parser.add_argument("--since", help="from timestamp or date (inclusive)")
    audit_parser.add_argument("--until", help="to timestamp or date (inclusive)")
    audit_parser.add_argument("--entity", help="filter by entity, e.g. order")
    audit_parser.add_argument("--actor-filter", help="filter by actor name")
    audit_parser.add_argument("--limit", type=int, default=10000, help="maximum events")
    audit_parser.add_argument("--out", help="write to this file instead of stdout")
    changes = leaf(feed, "stock-changes", "Stock deltas since a time", _feed_stock_changes)
    changes.add_argument("since", help="timestamp or date to aggregate from (inclusive)")
    shipments = leaf(
        feed,
        "shipments",
        "Export fixed-width shipment file (Frostline layout, not standard EDI)",
        _feed_shipments,
    )
    shipments.add_argument("--from", dest="from_date", help="period start YYYY-MM-DD")
    shipments.add_argument("--to", dest="to_date", help="period end YYYY-MM-DD (inclusive)")
    shipments.add_argument("--out", help="write to this file instead of stdout")
    parse = leaf(
        feed,
        "shipments-parse",
        "Validate/parse fixed-width shipment file (Frostline layout)",
        _feed_shipments_parse,
    )
    parse.add_argument("path", help="fixed-width shipment file to parse")
