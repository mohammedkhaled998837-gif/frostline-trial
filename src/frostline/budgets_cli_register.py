"""CLI registration for the budgets group leaves.

Split from :mod:`frostline.commands_budgets` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import budgets
from frostline.command_common import group, leaf
from frostline.commands_budgets import (
    _actual,
    _actuals,
    _approve,
    _centre_add,
    _centre_close,
    _centre_list,
    _centre_reopen,
    _centre_show,
    _create,
    _import,
    _line_annual,
    _line_remove,
    _line_set,
    _list,
    _lock,
    _report_forecast,
    _report_variance,
    _revisions,
    _show,
)


def _register_centre(leaves: Any) -> None:
    centre = group(leaves, "centre", "cost centre register")
    centre_add = leaf(centre, "add", "create a cost centre", _centre_add)
    centre_add.add_argument("code", help="cost centre code, unique estate-wide")
    centre_add.add_argument("name")
    centre_add.add_argument("--kind", choices=budgets.CENTRE_KINDS, default="operations")
    centre_add.add_argument("--site", help="site code the centre belongs to")
    centre_add.add_argument("--manager", default="")
    centre_add.add_argument("--note", default="")
    centre_list = leaf(centre, "list", "list cost centres", _centre_list)
    centre_list.add_argument("--status", choices=budgets.CENTRE_STATUSES)
    centre_list.add_argument("--kind", choices=budgets.CENTRE_KINDS)
    centre_show = leaf(centre, "show", "show one cost centre", _centre_show)
    centre_show.add_argument("code")
    centre_close = leaf(centre, "close", "close a centre to new lines/actuals", _centre_close)
    centre_close.add_argument("code")
    centre_reopen = leaf(centre, "reopen", "reopen a closed centre", _centre_reopen)
    centre_reopen.add_argument("code")


def _register_budget(leaves: Any) -> None:
    create = leaf(leaves, "create", "open a draft budget for a year", _create)
    create.add_argument("year", type=int)
    create.add_argument("--note", default="")
    listing = leaf(leaves, "list", "list budget years", _list)
    listing.add_argument("--status", choices=budgets.BUDGET_STATUSES)
    show = leaf(leaves, "show", "show a budget and its lines", _show)
    show.add_argument("year", type=int)

    line_set = leaf(leaves, "line-set", "plan one month for a centre/category", _line_set)
    line_set.add_argument("year", type=int)
    line_set.add_argument("centre")
    line_set.add_argument("category")
    line_set.add_argument("--month", type=int, required=True, help="month 1-12")
    line_set.add_argument("--amount-cents", type=int, required=True)
    line_set.add_argument("--reason", default="", help="required once approved (revision)")
    line_annual = leaf(
        leaves, "line-annual", "spread an annual amount over twelve months", _line_annual
    )
    line_annual.add_argument("year", type=int)
    line_annual.add_argument("centre")
    line_annual.add_argument("category")
    line_annual.add_argument("--annual-cents", type=int, required=True)
    line_annual.add_argument("--reason", default="", help="required once approved (revision)")
    line_remove = leaf(leaves, "line-remove", "remove one monthly line", _line_remove)
    line_remove.add_argument("year", type=int)
    line_remove.add_argument("centre")
    line_remove.add_argument("category")
    line_remove.add_argument("--month", type=int, required=True, help="month 1-12")
    line_remove.add_argument("--reason", default="", help="required once approved (revision)")

    approve = leaf(leaves, "approve", "approve a draft budget", _approve)
    approve.add_argument("year", type=int)
    lock = leaf(leaves, "lock", "lock an approved budget (terminal)", _lock)
    lock.add_argument("year", type=int)


def _register_actuals(leaves: Any) -> None:
    actual = leaf(leaves, "actual", "post one actual against an approved budget", _actual)
    actual.add_argument("year", type=int)
    actual.add_argument("centre")
    actual.add_argument("category")
    actual.add_argument("--month", type=int, required=True, help="month 1-12")
    actual.add_argument(
        "--amount-cents", type=int, required=True, help="signed cents; credits are negative"
    )
    actual.add_argument("--reference", default="", help="unique per year when given")
    actual.add_argument("--note", default="")
    importing = leaf(leaves, "import", "import actuals from a CSV file", _import)
    importing.add_argument("year", type=int)
    importing.add_argument("path", help="CSV: centre,category,month,amount_cents,reference,note")
    actuals = leaf(leaves, "actuals", "list actual postings for a year", _actuals)
    actuals.add_argument("year", type=int)
    actuals.add_argument("--centre")
    actuals.add_argument("--category")
    actuals.add_argument("--month", type=int)
    actuals.add_argument("--limit", type=int, default=1000)
    revisions = leaf(leaves, "revisions", "revision ledger for a budget year", _revisions)
    revisions.add_argument("year", type=int)


def _register_reports(leaves: Any) -> None:
    report = group(leaves, "report", "variance and forecast reporting")
    variance = leaf(report, "variance", "budget vs actual year-to-date", _report_variance)
    variance.add_argument("year", type=int)
    variance.add_argument("--through-month", type=int, help="YTD cut month 1-12")
    variance.add_argument("--centre")
    variance.add_argument("--category")
    forecast = leaf(report, "forecast", "run-rate forecast to year end", _report_forecast)
    forecast.add_argument("year", type=int)
    forecast.add_argument("--through-month", type=int, help="YTD cut month 1-12")
    forecast.add_argument("--centre")
    forecast.add_argument("--category")
