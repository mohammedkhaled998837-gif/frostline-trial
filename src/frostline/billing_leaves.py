"""Charge-once billing leaves shared by CLI command groups.

Tempering, dock detention, and contract shortfall all expose the
same four operator leaves over their billing services:
bill-preview / unbilled / billed / release, with identical
arguments. The factories and registration live here once; each
command module supplies its service functions, help text, and
table shape. Split from :mod:`frostline.command_common`, which
re-exports these names so existing callers keep one import path.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any

from frostline.command_scaffold import emit_document, emit_result, emit_rows, leaf


def bill_preview_handler(
    preview_fn: Any,
    *,
    exclude: Sequence[str],
    sections: Sequence[tuple[str | None, str, list[str]]],
) -> Any:
    """Handler for ``bill-preview CUSTOMER --from --to``."""

    def handler(args: argparse.Namespace) -> int:
        preview = preview_fn(
            args.conn,
            customer_code=args.customer,
            period_start=args.period_from,
            period_end=args.period_to,
        )
        return emit_document(args, preview, exclude=exclude, sections=sections)

    return handler


def unbilled_handler(
    unbilled_fn: Any,
    *,
    exclude: Sequence[str],
    sections: Sequence[tuple[str | None, str, list[str]]],
) -> Any:
    """Handler for ``unbilled [--customer] [--as-of]``."""

    def handler(args: argparse.Namespace) -> int:
        report = unbilled_fn(args.conn, customer_code=args.customer, as_of=args.as_of)
        return emit_document(args, report, exclude=exclude, sections=sections)

    return handler


def billed_handler(billed_fn: Any, columns: list[str]) -> Any:
    """Handler for ``billed [--invoice] [--customer] [--include-released]``."""

    def handler(args: argparse.Namespace) -> int:
        rows = billed_fn(
            args.conn,
            invoice_number=args.invoice,
            customer_code=args.customer,
            include_released=args.include_released,
        )
        return emit_rows(args, rows, columns)

    return handler


def release_handler(release_fn: Any) -> Any:
    """Handler for ``release INVOICE [--reason]``."""

    def handler(args: argparse.Namespace) -> int:
        return emit_result(
            args,
            release_fn(
                args.conn, invoice_number=args.invoice, reason=args.reason, actor=args.actor
            ),
        )

    return handler


def register_billing_leaves(
    leaves: Any,
    *,
    preview: Any,
    unbilled: Any,
    billed: Any,
    release: Any,
    preview_help: str,
    unbilled_help: str,
    billed_help: str,
    release_help: str,
) -> None:
    """Register the four charge-once billing leaves on a group."""
    bill_preview = leaf(leaves, "bill-preview", preview_help, preview)
    bill_preview.add_argument("customer")
    bill_preview.add_argument("--from", dest="period_from", required=True)
    bill_preview.add_argument("--to", dest="period_to", required=True)
    unbilled_leaf = leaf(leaves, "unbilled", unbilled_help, unbilled)
    unbilled_leaf.add_argument("--customer")
    unbilled_leaf.add_argument(
        "--as-of", help="age as of this date YYYY-MM-DD (default: today UTC)"
    )
    billed_leaf = leaf(leaves, "billed", billed_help, billed)
    billed_leaf.add_argument("--invoice")
    billed_leaf.add_argument("--customer")
    billed_leaf.add_argument(
        "--include-released", action="store_true", help="also show released (void) claims"
    )
    release_leaf = leaf(leaves, "release", release_help, release)
    release_leaf.add_argument("invoice")
    release_leaf.add_argument("--reason", default="")
