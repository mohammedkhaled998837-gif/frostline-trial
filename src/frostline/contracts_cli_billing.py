"""Shortfall billing and report leaf handlers for the contracts group.

Split from :mod:`frostline.commands_contracts` (which owns the
contract, tier, and lifecycle handlers plus registration) so each
module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline import contracts_reports, shortfall_billing
from frostline.command_common import (
    bill_preview_handler,
    billed_handler,
    emit_result,
    emit_rows,
    release_handler,
    unbilled_handler,
)
from frostline.contracts_common import CONTRACT_STATUSES

EXPIRING_COLUMNS = [
    "number",
    "customer_code",
    "valid_to",
    "days_remaining",
    "committed_units_per_month",
]


def _report_shortfall(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        contracts_reports.shortfall_report(args.conn, args.number, month=args.month),
    )


_bill_preview = bill_preview_handler(
    shortfall_billing.preview_shortfall_billing,
    exclude=("lines", "contract_months", "unpriced"),
    sections=(
        (
            "Contract-months to bill",
            "contract_months",
            ["contract_number", "month", "shortfall_unit_days", "fee_display"],
        ),
        (
            "Settled but unpriced (no storage rate yet)",
            "unpriced",
            ["contract_number", "month", "shortfall_unit_days"],
        ),
    ),
)
_unbilled = unbilled_handler(
    shortfall_billing.unbilled_shortfall,
    exclude=("contract_months", "unpriced", "buckets", "bucket_cents"),
    sections=(
        (
            "Unbilled shortfall",
            "contract_months",
            [
                "contract_number",
                "customer_code",
                "month",
                "window_end",
                "age_days",
                "fee_display",
            ],
        ),
        (
            "Settled but unpriced (no storage rate yet)",
            "unpriced",
            ["contract_number", "customer_code", "month", "window_end", "age_days"],
        ),
    ),
)
_billed = billed_handler(
    shortfall_billing.billed_shortfall,
    [
        "contract_number",
        "month",
        "customer_code",
        "invoice_number",
        "invoice_status",
        "shortfall_unit_days",
        "charge_display",
        "billed_at",
        "active",
    ],
)
_release = release_handler(shortfall_billing.release_shortfall_charges)


def _report_summary(args: argparse.Namespace) -> int:
    summary = contracts_reports.contracts_summary(args.conn, on_date=args.on_date)
    if args.json:
        return emit_result(args, summary)
    counts = summary["counts"]
    print(  # noqa: T201
        "contracts: " + ", ".join(f"{status} {counts[status]}" for status in CONTRACT_STATUSES)
    )
    return emit_rows(args, summary["expiring"], EXPIRING_COLUMNS)
