"""Registration and output scaffolding for CLI command groups.

Split from :mod:`frostline.command_common` at the scaffolding seam:
leaf/group registration, result printing (JSON for scripts, aligned
tables and records for operators), and the shared table shapes live
here; the handler factories live there. ``command_common``
re-exports these names so existing callers keep one import path.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any

from frostline.argsutil import add_common
from frostline.render import emit, print_dict_table, print_heading, print_record

# Column order shared by the invoice-aging and credit-aging tables.
AGING_COLUMNS = [
    "customer_code",
    "current",
    "days_1_30",
    "days_31_60",
    "days_61_90",
    "days_90_plus",
    "total_display",
]

# Forecast tables share one row shape: a product label column built
# from customer_code/sku, then these entry fields in display order,
# with None (no stock-out date, undefined MAPE) rendered as "-".
FORECAST_DEMAND_FIELDS = [
    "avg_daily_units",
    "ma7_units",
    "ma28_units",
    "trend_units_per_day",
    "forecast_total_units",
    "available_units",
    "days_of_cover",
    "stockout_date",
    "risk",
]
FORECAST_STOCKOUT_FIELDS = [
    "available_units",
    "expiry_adjusted_units",
    "avg_daily_units",
    "days_of_cover",
    "stockout_date",
    "risk",
]
FORECAST_REPLENISHMENT_FIELDS = [
    "forecast_demand_units",
    "available_units",
    "days_of_cover",
    "stockout_date",
    "risk",
    "suggested_units",
]
FORECAST_BACKTEST_FIELDS = [
    "actual_units",
    "predicted_units",
    "model_mae_units",
    "model_mape_percent",
    "naive_mae_units",
    "naive_mape_percent",
]


def forecast_rows(entries: list[dict[str, Any]], fields: Sequence[str]) -> list[list[Any]]:
    """Table rows for a forecast report: product label, then ``fields``."""
    return [
        [f"{entry['customer_code']}:{entry['sku']}"]
        + ["-" if entry[field] is None else entry[field] for field in fields]
        for entry in entries
    ]


def leaf(subparsers: Any, name: str, help_text: str, handler: Any) -> argparse.ArgumentParser:
    """Register one leaf command with the common options attached."""
    parser: argparse.ArgumentParser = subparsers.add_parser(name, help=help_text)
    parser.set_defaults(handler=handler)
    add_common(parser)
    return parser


def group(subparsers: Any, name: str, help_text: str) -> Any:
    """Register a command group and return its subparsers action."""
    parser: argparse.ArgumentParser = subparsers.add_parser(name, help=help_text)
    return parser.add_subparsers(dest=f"{name}_command", metavar="COMMAND")


def emit_result(args: argparse.Namespace, payload: Any) -> int:
    """Print one result (record, list, or scalar) and succeed."""
    emit(payload, as_json=args.json)
    return 0


def emit_rows(args: argparse.Namespace, rows: list[dict[str, Any]], columns: list[str]) -> int:
    """Print rows as JSON, or as a table of the chosen columns."""
    if args.json:
        emit(rows, as_json=True)
    else:
        print_dict_table(columns, rows)
    return 0


def emit_report_rows(
    args: argparse.Namespace,
    report: dict[str, Any],
    rows: list[dict[str, Any]],
    columns: list[str],
) -> int:
    """Print a report dict as JSON, or just its rows as a table."""
    if args.json:
        emit(report, as_json=True)
    else:
        print_dict_table(columns, rows)
    return 0


def emit_document(
    args: argparse.Namespace,
    payload: dict[str, Any],
    *,
    exclude: Sequence[str] = (),
    sections: Sequence[tuple[str | None, str, list[str]]] = (),
) -> int:
    """Print a document: header record plus optional row sections.

    JSON carries the whole payload. The human view prints the payload
    minus ``exclude``d keys as a record, then each non-empty section
    (``(title, key, columns)``) as a table; a ``None`` title separates
    the table with a blank line instead of a heading.
    """
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record({k: v for k, v in payload.items() if k not in exclude})
    for title, key, columns in sections:
        rows = payload.get(key) or []
        if rows:
            print_heading(title)
            print_dict_table(columns, rows)
    return 0


def emit_files_document(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    """Print a bundle document: header record plus its files table."""
    return emit_document(
        args,
        payload,
        exclude=("files",),
        sections=(("Files", "files", ["name", "bytes", "sha256"]),),
    )
