"""Presentation helpers for the receipt CLI group.

Split from :mod:`frostline.commands_receiving` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline.command_common import emit_rows
from frostline.render import emit, print_dict_table, print_record

_RECEIPT_COLUMNS = [
    "reference",
    "customer_code",
    "status",
    "expected_at",
    "dock_door",
    "expected_qty",
    "received_qty",
    "damaged_qty",
    "progress_percent",
]

_LINE_COLUMNS = [
    "id",
    "sku",
    "lot_code",
    "expiry_date",
    "expected_qty",
    "received_qty",
    "damaged_qty",
    "short_qty",
    "over_qty",
    "line_status",
    "location_code",
]


def _emit_receipt(args: argparse.Namespace, summary: dict[str, Any]) -> int:
    if args.json:
        emit(summary, as_json=True)
        return 0
    header = {
        key: summary[key]
        for key in (
            "reference",
            "customer_code",
            "status",
            "expected_at",
            "arrived_at",
            "completed_at",
            "dock_door",
            "carrier",
            "progress_percent",
            "note",
        )
    }
    print_record(header)
    print()  # noqa: T201
    print_dict_table(_LINE_COLUMNS, summary["lines"])
    totals = summary["totals"]
    print(  # noqa: T201
        f"\nTotals: expected {totals['expected_qty']}, received {totals['received_qty']}, "
        f"damaged {totals['damaged_qty']}, short {totals['short_qty']}, "
        f"over {totals['over_qty']}"
    )
    return 0


def _emit_receipt_list(args: argparse.Namespace, rows: list[dict[str, Any]]) -> int:
    columns = list(_RECEIPT_COLUMNS)
    if rows and "overdue" in rows[0]:
        columns.append("overdue")
    return emit_rows(args, rows, columns)
