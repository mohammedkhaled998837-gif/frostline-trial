"""CLI registration for the count, damage, and expiry group leaves.

Split from :mod:`frostline.commands_counts` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

import argparse

from frostline.argsutil import add_pagination
from frostline.command_common import group
from frostline.command_common import leaf as _leaf
from frostline.commands_counts import (
    _count_accuracy,
    _count_blind,
    _count_cancel,
    _count_complete,
    _count_due,
    _count_list,
    _count_record,
    _count_show,
    _count_start,
    _damage_list,
    _damage_quarantine,
    _damage_report,
    _damage_resolve,
    _damage_show,
    _damage_summary,
    _expiry_dispose,
    _expiry_near,
    _expiry_release,
    _expiry_stock,
    _expiry_sweep,
)


def _register_count(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    leaves = group(subparsers, "count", "cycle counts")

    start = _leaf(leaves, "start", "start a count at a location", _count_start)
    start.add_argument("location", help="location code")
    start.add_argument("--by", default=None, help="who is counting")
    start.add_argument("--note", default=None)

    record = _leaf(leaves, "record", "record a counted quantity", _count_record)
    record.add_argument("count_id", type=int)
    record.add_argument("--lot", required=True, help="lot id, lot code, or CUSTOMER:SKU:LOT")
    record.add_argument("--qty", type=int, required=True, help="counted quantity")

    show = _leaf(leaves, "show", "show a count and its variances", _count_show)
    show.add_argument("count_id", type=int)
    show.add_argument("--blind", action="store_true", help="hide expected quantities")

    blind = _leaf(leaves, "blind", "print the blind count sheet", _count_blind)
    blind.add_argument("count_id", type=int)

    complete = _leaf(leaves, "complete", "apply variances and close", _count_complete)
    complete.add_argument("count_id", type=int)
    complete.add_argument(
        "--allow-uncounted",
        action="store_true",
        help="treat uncounted lines as correct",
    )
    complete.add_argument("--note", default=None)

    cancel = _leaf(leaves, "cancel", "cancel without applying", _count_cancel)
    cancel.add_argument("count_id", type=int)
    cancel.add_argument("--note", default=None)

    listing = _leaf(leaves, "list", "list counts", _count_list)
    listing.add_argument("--status", default=None, choices=["open", "completed", "cancelled"])
    listing.add_argument("--location", default=None, help="location code")
    add_pagination(listing)

    due = _leaf(leaves, "due", "locations due for counting", _count_due)
    due.add_argument("--days", type=int, default=90, help="count interval in days")
    due.add_argument("--as-of", default=None, help="reference date YYYY-MM-DD")

    accuracy = _leaf(leaves, "accuracy", "inventory accuracy for a period", _count_accuracy)
    accuracy.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    accuracy.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")


def _register_damage(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    leaves = group(subparsers, "damage", "damage events and quarantine")

    report = _leaf(leaves, "report", "report damaged units", _damage_report)
    report.add_argument("--lot", required=True, help="lot id, lot code, or CUSTOMER:SKU:LOT")
    report.add_argument("--location", required=True, help="location code")
    report.add_argument("--qty", type=int, required=True)
    report.add_argument("--reason", required=True)
    report.add_argument(
        "--disposition",
        default="quarantine",
        choices=["quarantine", "dispose", "return"],
    )
    report.add_argument(
        "--quarantine-location",
        default=None,
        help="quarantine location code (default: best in the same chamber)",
    )

    listing = _leaf(leaves, "list", "list damage events", _damage_list)
    listing.add_argument("--status", default=None, choices=["open", "resolved"])
    listing.add_argument("--customer", default=None, help="customer code")
    listing.add_argument("--disposition", default=None, choices=["quarantine", "dispose", "return"])
    listing.add_argument("--since", default=None, help="YYYY-MM-DD")
    listing.add_argument("--until", default=None, help="YYYY-MM-DD")
    add_pagination(listing)

    show = _leaf(leaves, "show", "show one damage event", _damage_show)
    show.add_argument("event_id", type=int)

    resolve = _leaf(leaves, "resolve", "resolve a damage event", _damage_resolve)
    resolve.add_argument("event_id", type=int)
    resolve.add_argument("--note", default=None)

    summary = _leaf(leaves, "summary", "damage totals for a period", _damage_summary)
    summary.add_argument("--since", default=None, help="YYYY-MM-DD")
    summary.add_argument("--until", default=None, help="YYYY-MM-DD")

    _leaf(leaves, "quarantine", "stock sitting in quarantine", _damage_quarantine)


def _register_expiry(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    leaves = group(subparsers, "expiry", "expiry warnings, sweeps, disposal")

    sweep = _leaf(leaves, "sweep", "mark expired lots and quarantine stock", _expiry_sweep)
    sweep.add_argument("--as-of", default=None, help="reference date YYYY-MM-DD")
    sweep.add_argument(
        "--no-move",
        action="store_true",
        help="mark and report only; do not move stock to quarantine",
    )

    near = _leaf(leaves, "near", "lots expiring soon", _expiry_near)
    near.add_argument("--days", type=int, default=30)
    near.add_argument("--as-of", default=None, help="reference date YYYY-MM-DD")
    near.add_argument("--customer", default=None, help="customer code")

    release = _leaf(leaves, "release", "release a lot from quarantine", _expiry_release)
    release.add_argument("lot", help="lot id, lot code, or CUSTOMER:SKU:LOT")
    release.add_argument("--reason", required=True)
    release.add_argument("--to", default=None, help="working location to move units back to")

    dispose = _leaf(leaves, "dispose-expired", "dispose of expired stock", _expiry_dispose)
    dispose.add_argument("--yes", action="store_true", help="confirm destruction of stock")
    dispose.add_argument("--customer", default=None, help="customer code")

    _leaf(leaves, "stock", "stock still held on expired lots", _expiry_stock)
