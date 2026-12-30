"""CLI group: monthly chamber energy budgets.

Examples:
    frostline chamber-budgets create FZ-01 2026-12 12500 --alert-percent 90
    frostline chamber-budgets create CH-01 2026-12 8000.5
    frostline chamber-budgets list --month 2026-12
    frostline chamber-budgets update FZ-01 2026-12 --kwh 13000
    frostline chamber-budgets variance 2026-12
    frostline chamber-budgets delete FZ-01 2026-12

A budget pins one chamber to one calendar month and a kWh
ceiling. ``variance`` joins the month's enabled budgets
against the chamber meters' consumption, worst first, and
exits 1 while any chamber is over its ceiling so scripts can
gate on it. A chamber nothing meters reports as unmetered,
never as zero consumption.
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import chamberbudget
from frostline.command_common import list_handler, result_handler
from frostline.command_scaffold import emit_result, emit_rows, group, leaf
from frostline.energy_values import parse_kwh_milli

_BUDGET_COLUMNS = ["chamber_code", "period_month", "budget_kwh", "alert_percent", "enabled", "note"]
_VARIANCE_COLUMNS = [
    "chamber_code",
    "period_month",
    "budget_kwh",
    "actual_kwh",
    "variance_kwh",
    "percent_used_bp",
    "status",
    "complete",
]

_list = list_handler(
    chamberbudget.list_budgets,
    _BUDGET_COLUMNS,
    filters=(
        ("chamber_code", "chamber"),
        ("period_month", "month"),
        ("enabled", "enabled"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)
_show = result_handler(
    chamberbudget.get_budget, positional=("chamber_code", "period_month"), actor=False
)
_delete = result_handler(chamberbudget.delete_budget, positional=("chamber_code", "period_month"))


def _create(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        chamberbudget.create_budget(
            args.conn,
            args.chamber_code,
            args.period_month,
            parse_kwh_milli(args.kwh, field="budget"),
            alert_percent=args.alert_percent,
            note=args.note,
            enabled=args.enabled,
            actor=args.actor,
        ),
    )


def _update(args: argparse.Namespace) -> int:
    return emit_result(
        args,
        chamberbudget.update_budget(
            args.conn,
            args.chamber_code,
            args.period_month,
            budget_milli_kwh=(
                parse_kwh_milli(args.kwh, field="budget") if args.kwh is not None else None
            ),
            alert_percent=args.alert_percent,
            note=args.note,
            enabled=args.enabled,
            actor=args.actor,
        ),
    )


def _variance(args: argparse.Namespace) -> int:
    rows = chamberbudget.variance_report(
        args.conn, args.period_month, chamber_code=args.chamber, limit=args.limit
    )
    emit_rows(args, rows, _VARIANCE_COLUMNS)
    return 1 if any(row["status"] == "over" for row in rows) else 0


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "chamber-budgets", "monthly chamber energy budgets")
    create = leaf(leaves, "create", "record one chamber's ceiling for one month", _create)
    create.add_argument("chamber_code", help="chamber code, e.g. FZ-01")
    create.add_argument("period_month", help="calendar month, YYYY-MM")
    create.add_argument("kwh", help="monthly ceiling in kWh, e.g. 12500 or 8000.5")
    create.add_argument("--alert-percent", type=int, default=90, help="tight share of ceiling")
    create.add_argument("--note", help="free-text note")
    create.add_argument(
        "--disabled", dest="enabled", action="store_false", help="park it: off the report"
    )
    list_leaf = leaf(leaves, "list", "list chamber energy budgets", _list)
    list_leaf.add_argument("--chamber", help="only this chamber")
    list_leaf.add_argument("--month", help="only this month, YYYY-MM")
    state = list_leaf.add_mutually_exclusive_group()
    state.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    state.add_argument("--disabled", dest="enabled", action="store_false")
    list_leaf.add_argument("--limit", type=int, default=200)
    list_leaf.add_argument("--offset", type=int, default=0)
    show = leaf(leaves, "show", "show one chamber energy budget", _show)
    show.add_argument("chamber_code", help="chamber code, e.g. FZ-01")
    show.add_argument("period_month", help="calendar month, YYYY-MM")
    update = leaf(leaves, "update", "change ceiling, alert share, note, or state", _update)
    update.add_argument("chamber_code", help="chamber code, e.g. FZ-01")
    update.add_argument("period_month", help="calendar month, YYYY-MM")
    update.add_argument("--kwh", help="new monthly ceiling in kWh")
    update.add_argument("--alert-percent", type=int, help="new tight share of ceiling")
    update.add_argument("--note", help="replace the note (empty clears it)")
    update_state = update.add_mutually_exclusive_group()
    update_state.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    update_state.add_argument("--disabled", dest="enabled", action="store_false")
    delete = leaf(leaves, "delete", "delete a budget outright", _delete)
    delete.add_argument("chamber_code", help="chamber code, e.g. FZ-01")
    delete.add_argument("period_month", help="calendar month, YYYY-MM")
    variance = leaf(
        leaves, "variance", "budgets against metered use, worst first (exit 1 if over)", _variance
    )
    variance.add_argument("period_month", help="calendar month, YYYY-MM")
    variance.add_argument("--chamber", help="only this chamber")
    variance.add_argument("--limit", type=int, default=200)
