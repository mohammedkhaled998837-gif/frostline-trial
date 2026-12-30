"""CLI leaf handlers for the downstream system-to-system feeds.

Split from :mod:`frostline.commands_interchange` (which keeps the
snapshot and label handlers plus ``register``) so each module stays
reviewable. The feed handlers serve the integrations: bulk order
import, the audit JSON Lines feed, stock changes since a timestamp,
and the fixed-width shipment file (Frostline layout; export and
parse). That layout is not EDIFACT, X12, or any other standard EDI
format.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from frostline import interchange
from frostline.errors import ValidationError
from frostline.render import emit, print_table
from frostline.timeutil import parse_date, today_utc


def _write_text(path: str, text: str) -> None:
    target = Path(path).expanduser()
    if str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="")


# -- feed ---------------------------------------------------------------------


def _feed_orders(args: argparse.Namespace) -> int:
    summary = interchange.import_orders_file(
        args.conn,
        args.path,
        feed_format=args.format,
        on_duplicate="skip" if args.skip_duplicates else "error",
        dry_run=args.dry_run,
        actor=args.actor,
    )
    if args.json:
        emit(summary, as_json=True)
    else:
        verb = "would create" if summary["dry_run"] else "created"
        print(f"{verb} {len(summary['created'])} order(s): {', '.join(summary['created'])}")  # noqa: T201
        if summary["skipped"]:
            print(f"skipped duplicates: {', '.join(summary['skipped'])}")  # noqa: T201
        for error in summary["errors"]:
            print(f"error: {error['reference']}: {error['error']}")  # noqa: T201
    return 1 if summary["errors"] else 0


def _feed_audit(args: argparse.Namespace) -> int:
    text = interchange.audit_feed_jsonl(
        args.conn,
        since=args.since,
        until=args.until,
        entity=args.entity,
        actor=args.actor_filter,
        limit=args.limit,
    )
    if args.out:
        _write_text(args.out, text)
        emit({"path": args.out, "events": text.count("\n")}, as_json=args.json)
    elif args.json:
        events = [json.loads(line) for line in text.splitlines() if line]
        emit({"events": events, "count": len(events)}, as_json=True)
    else:
        print(text, end="")  # noqa: T201
    return 0


def _feed_stock_changes(args: argparse.Namespace) -> int:
    result = interchange.stock_changes(args.conn, since=args.since)
    if args.json:
        emit(result, as_json=True)
    else:
        print_table(
            ["customer", "sku", "lot", "location", "net delta", "movements", "current qty"],
            [
                [
                    change["customer_code"],
                    change["sku"],
                    change["lot_code"],
                    change["location_code"],
                    change["net_delta"],
                    change["movements"],
                    change["current_qty_units"],
                ]
                for change in result["changes"]
            ],
        )
        print(f"shipped units in window: {result['shipped_units']}")  # noqa: T201
    return 0


def _feed_shipments(args: argparse.Namespace) -> int:
    today = today_utc()
    start = args.from_date or today.replace(day=1).isoformat()
    end = args.to_date or today.isoformat()
    parse_date(start, field="from date")
    parse_date(end, field="to date")
    text = interchange.export_shipments_fixed_width(args.conn, period_start=start, period_end=end)
    if args.out:
        _write_text(args.out, text)
        emit(
            {
                "format": "fixed-width shipment file (Frostline layout)",
                "path": args.out,
                "period_start": start,
                "period_end": end,
                "records": max(text.count("\n") - 2, 0),
            },
            as_json=args.json,
        )
    elif args.json:
        emit(
            {
                "format": "fixed-width shipment file (Frostline layout)",
                "period_start": start,
                "period_end": end,
                "fixed_width_shipments": text,
            },
            as_json=True,
        )
    else:
        print(text, end="")  # noqa: T201
    return 0


def _feed_shipments_parse(args: argparse.Namespace) -> int:
    source = Path(args.path).expanduser()
    if not source.is_file():
        raise ValidationError(f"fixed-width shipment file not found: {source}")
    result = interchange.parse_shipments_fixed_width(source.read_text(encoding="utf-8-sig"))
    if args.json:
        emit(result, as_json=True)
    else:
        print(  # noqa: T201
            f"{result['record_count']} shipment record(s), "
            f"{result['total_qty_units']} units, "
            f"period {result['period_start']} to {result['period_end']}"
        )
        print_table(
            ["order", "customer", "sku", "lot", "qty", "ship date", "expiry"],
            [
                [
                    row["order_reference"],
                    row["customer_code"],
                    row["sku"],
                    row["lot_code"],
                    row["qty_units"],
                    row["ship_date"],
                    row["expiry_date"],
                ]
                for row in result["shipments"]
            ],
        )
    return 0
