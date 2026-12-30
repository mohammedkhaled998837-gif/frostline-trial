"""CLI registration for the contracts group leaves.

Split from :mod:`frostline.commands_contracts` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.command_common import group, leaf, register_billing_leaves
from frostline.commands_contracts import (
    _activate,
    _bill_preview,
    _billed,
    _expire,
    _release,
    _renew,
    _report_shortfall,
    _report_summary,
    _terminate,
    _tier_add,
    _tier_remove,
    _unbilled,
)


def _register_tiers(leaves: Any) -> None:
    tier = group(leaves, "tier", "volume rate tiers on a draft contract")
    add = leaf(tier, "add", "add a tier overriding card rates at a volume", _tier_add)
    add.add_argument("number")
    add.add_argument("--min-unit-days", type=int, required=True, help="unit-days threshold reached")
    add.add_argument("--storage", help="storage per unit-day, e.g. 0.08")
    add.add_argument("--receiving", help="receiving per unit, e.g. 0.40")
    add.add_argument("--picking", help="picking per unit, e.g. 0.25")
    add.add_argument("--shipping", help="shipping per order, e.g. 4.00")
    remove = leaf(tier, "remove", "drop a tier by threshold", _tier_remove)
    remove.add_argument("number")
    remove.add_argument("--min-unit-days", type=int, required=True)


def _register_lifecycle(leaves: Any) -> None:
    activate = leaf(leaves, "activate", "activate a draft contract", _activate)
    activate.add_argument("number")
    terminate = leaf(leaves, "terminate", "cancel a draft or active contract", _terminate)
    terminate.add_argument("number")
    terminate.add_argument("--reason", required=True)
    expire = leaf(leaves, "expire", "mark an active contract past its window expired", _expire)
    expire.add_argument("number")
    expire.add_argument("--on-date", help="expiry check date YYYY-MM-DD (default today)")
    renew = leaf(leaves, "renew", "draft the successor contract, copying terms", _renew)
    renew.add_argument("number")
    renew.add_argument("--valid-from", required=True, help="renewal start YYYY-MM-DD")
    renew.add_argument("--valid-to", required=True, help="renewal end YYYY-MM-DD")
    report = group(leaves, "report", "commitment shortfall and portfolio summary")
    shortfall = leaf(
        report, "shortfall", "committed vs actual unit-days for a month", _report_shortfall
    )
    shortfall.add_argument("number")
    shortfall.add_argument("--month", required=True, help="calendar month YYYY-MM")
    summary = leaf(report, "summary", "counts by status and contracts ending soon", _report_summary)
    summary.add_argument("--on-date", help="summary date YYYY-MM-DD (default today)")


def _register_billing(leaves: Any) -> None:
    register_billing_leaves(
        leaves,
        preview=_bill_preview,
        unbilled=_unbilled,
        billed=_billed,
        release=_release,
        preview_help="shortfall the next invoice would charge",
        unbilled_help="settled shortfall not yet invoiced",
        billed_help="shortfall claimed by invoices",
        release_help="release a void invoice's shortfall for rebilling",
    )
