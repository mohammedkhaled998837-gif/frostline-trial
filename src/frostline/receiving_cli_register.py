"""CLI registration for the receipt group leaves.

Split from :mod:`frostline.commands_receiving` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.argsutil import add_pagination
from frostline.command_common import leaf as _leaf
from frostline.commands_receiving import (
    _add_line,
    _arrive,
    _cancel,
    _complete,
    _create,
    _discrepancies,
    _list,
    _receive,
    _schedule,
    _show,
    _start,
    _suggest_putaway,
)


def _register_lifecycle(subparsers: Any) -> None:
    create = _leaf(subparsers, "create", "book an expected delivery", _create)
    create.add_argument(
        "reference",
        help="authorization number from the delivery paperwork, e.g. AUTH-1001; "
        "a duplicate is refused",
    )
    create.add_argument("--customer", required=True, help="customer code")
    create.add_argument("--expected-at", help="expected arrival, ISO 8601 UTC or date")
    create.add_argument("--dock-door", help="planned dock door")
    create.add_argument("--carrier", help="carrier name")
    create.add_argument("--note", help="free-text note")
    create.add_argument(
        "--line",
        action="append",
        metavar="SKU:LOT:QTY[:EXPIRY]",
        help="expected line; repeat for more lines",
    )
    create.add_argument(
        "--allow-expired",
        action="store_true",
        help="allow lines whose expiry date is already past",
    )

    add_line = _leaf(subparsers, "add-line", "add an expected line", _add_line)
    add_line.add_argument("reference")
    add_line.add_argument("--sku", required=True)
    add_line.add_argument("--lot", required=True, help="lot code")
    add_line.add_argument("--qty", required=True, type=int, help="expected quantity")
    add_line.add_argument("--expiry", help="expiry date YYYY-MM-DD")
    add_line.add_argument("--allow-expired", action="store_true")

    arrive = _leaf(subparsers, "arrive", "mark the truck arrived", _arrive)
    arrive.add_argument("reference")
    arrive.add_argument("--at", help="arrival time, ISO 8601 UTC (default: now)")
    arrive.add_argument("--dock-door", help="dock door actually used")

    start = _leaf(subparsers, "start", "start unloading", _start)
    start.add_argument("reference")

    receive = _leaf(subparsers, "receive", "receive units against a line", _receive)
    receive.add_argument("reference")
    receive.add_argument("--line", required=True, type=int, help="receipt line id")
    receive.add_argument("--qty", type=int, default=0, help="good units received")
    receive.add_argument("--location", help="putaway location code for good units")
    receive.add_argument("--damaged", type=int, default=0, help="damaged units")
    receive.add_argument("--damaged-location", help="quarantine location code for damaged units")
    receive.add_argument("--damage-reason", help="why the units are damaged")
    receive.add_argument("--allow-over", action="store_true", help="accept more than expected")
    receive.add_argument("--allow-expired", action="store_true", help="accept expired-dated goods")

    complete = _leaf(subparsers, "complete", "complete the receipt", _complete)
    complete.add_argument("reference")
    complete.add_argument(
        "--short-close",
        action="store_true",
        help="complete despite shortages (requires --note)",
    )
    complete.add_argument("--note", help="completion or short-close note")

    cancel = _leaf(subparsers, "cancel", "cancel before any units land", _cancel)
    cancel.add_argument("reference")
    cancel.add_argument("--reason", help="cancellation reason")


def _register_queries(subparsers: Any) -> None:
    listing = _leaf(subparsers, "list", "list receipts with totals", _list)
    listing.add_argument("--customer", help="filter by customer code")
    listing.add_argument("--status", help="filter by status")
    listing.add_argument("--from", dest="expected_from", help="expected from date")
    listing.add_argument("--to", dest="expected_to", help="expected to date")
    add_pagination(listing)

    show = _leaf(subparsers, "show", "show one receipt with lines", _show)
    show.add_argument("reference")

    schedule = _leaf(subparsers, "schedule", "dock schedule for a day", _schedule)
    schedule.add_argument("--date", help="schedule date YYYY-MM-DD (default: today)")

    discrepancies = _leaf(subparsers, "discrepancies", "short/over/damaged report", _discrepancies)
    discrepancies.add_argument("--from", dest="start", required=True, help="start date")
    discrepancies.add_argument("--to", dest="end", required=True, help="end date")

    suggest = _leaf(
        subparsers,
        "suggest-putaway",
        "rank putaway locations for a line",
        _suggest_putaway,
    )
    suggest.add_argument("reference")
    suggest.add_argument("--line", required=True, type=int, help="receipt line id")
    suggest.add_argument("--qty", type=int, help="units to place; filters by free space")
    suggest.add_argument("--limit", type=int, default=5, help="suggestions to show")
