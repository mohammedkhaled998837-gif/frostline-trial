"""Stock, balance, and report handlers for the pallets CLI group.

Split from :mod:`frostline.commands_pallets` (which keeps registration
and re-exports these names) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import pallets, pallets_reports
from frostline.command_common import emit_document, emit_result, emit_rows

BALANCE_COLUMNS = [
    "customer_code",
    "pallet_type_code",
    "balance",
    "owed_by",
    "deposit_cents",
    "liability",
]


def _stock(args: argparse.Namespace) -> int:
    if args.type_code:
        return emit_result(args, pallets_reports.stock_on_hand(args.conn, args.type_code))
    rows = [
        pallets_reports.stock_on_hand(args.conn, record["code"])
        for record in pallets.list_pallet_types(args.conn)
    ]
    return emit_rows(
        args, rows, ["pallet_type_code", "exchangeable", "status", "stock_on_hand", "repair_pool"]
    )


def _balance(args: argparse.Namespace) -> int:
    if args.customer:
        rows = pallets_reports.customer_balance(args.conn, args.customer, type_code=args.type_code)
    else:
        rows = pallets_reports.balance_report(args.conn)
        if args.type_code:
            rows = [row for row in rows if row["pallet_type_code"] == args.type_code.upper()]
    return emit_rows(args, rows, BALANCE_COLUMNS)


def _liability(args: argparse.Namespace) -> int:
    report = pallets_reports.deposit_liability(args.conn)
    return emit_document(
        args,
        report,
        exclude=("customers", "balances"),
        sections=(
            (
                "Customers",
                "customers",
                [
                    "customer_code",
                    "pallets_owed_by_customer",
                    "pallets_owed_to_customer",
                    "liability",
                ],
            ),
            ("Balances", "balances", BALANCE_COLUMNS),
        ),
    )


def _aging(args: argparse.Namespace) -> int:
    report = pallets_reports.aging_report(args.conn, as_of=args.as_of, customer_code=args.customer)
    return emit_document(
        args,
        report,
        exclude=("rows",),
        sections=(
            (
                "Outstanding by customer and type",
                "rows",
                [
                    "customer_code",
                    "pallet_type_code",
                    "outstanding",
                    "excess_credit",
                    "oldest_shipped_on",
                    "oldest_age_days",
                    "days_0_30",
                    "days_31_60",
                    "days_61_90",
                    "days_90_plus",
                ],
            ),
        ),
    )


def _verify(args: argparse.Namespace) -> int:
    report = pallets_reports.verify_pallets(args.conn)
    emit_document(
        args,
        report,
        exclude=("violations", "types"),
        sections=(
            (
                "Violations",
                "violations",
                ["movement_id", "pallet_type_code", "kind", "qty", "customer_code", "problem"],
            ),
            (
                "Types",
                "types",
                ["pallet_type_code", "stock_on_hand", "repair_pool", "customers_with_balance"],
            ),
        ),
    )
    return 0 if report["ok"] else 1
