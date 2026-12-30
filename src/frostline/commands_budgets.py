"""CLI group: budgets (cost centres, annual budgets, actuals).

Examples:
    frostline budgets centre add HALL-A "Chamber hall A" --kind warehouse --site NORTH
    frostline budgets create 2027
    frostline budgets line-annual 2027 HALL-A ENERGY --annual-cents 12000000
    frostline budgets line-set 2027 HALL-A LABOUR --month 1 --amount-cents 850000
    frostline budgets approve 2027
    frostline budgets actual 2027 HALL-A ENERGY --month 1 \\
        --amount-cents 1042500 --reference INV-881
    frostline budgets import 2027 actuals.csv
    frostline budgets report variance 2027 --through-month 6
    frostline budgets report forecast 2027 --through-month 6
    frostline budgets revisions 2027
    frostline budgets lock 2027

Money is exact integer cents. Draft lines edit freely; after
approval every line change needs --reason and lands in the revision
ledger. Actuals post only against an approved, unlocked budget.
The import file is CSV with a header row:
centre,category,month,amount_cents,reference,note
(reference and note may be empty; a reference already posted is
skipped, so re-importing the same file is safe.)
"""

from __future__ import annotations

from typing import Any

from frostline import budgets, budgets_reports
from frostline.command_common import (
    document_handler,
    group,
    list_handler,
    report_handler,
    result_handler,
)

CENTRE_COLUMNS = ["code", "name", "kind", "status", "site_code", "manager"]
BUDGET_COLUMNS = ["year", "status", "line_count", "planned_cents", "actual_cents"]
LINE_COLUMNS = ["cost_centre_code", "category", "month", "amount_cents"]
ACTUAL_COLUMNS = [
    "month",
    "cost_centre_code",
    "category",
    "amount_cents",
    "source",
    "reference",
    "note",
]
REVISION_COLUMNS = [
    "revision_no",
    "kind",
    "cost_centre_code",
    "category",
    "month",
    "old_amount_cents",
    "new_amount_cents",
    "reason",
    "actor",
]
VARIANCE_COLUMNS = [
    "cost_centre_code",
    "category",
    "budget_ytd_cents",
    "actual_ytd_cents",
    "variance_cents",
    "variance_bp",
    "budget_year_cents",
    "remaining_year_cents",
]
FORECAST_COLUMNS = [
    "cost_centre_code",
    "category",
    "actual_ytd_cents",
    "monthly_run_rate_cents",
    "forecast_year_cents",
    "budget_year_cents",
    "forecast_variance_cents",
]


_centre_add = result_handler(
    budgets.create_cost_centre,
    [
        ("code", "code"),
        ("name", "name"),
        ("kind", "kind"),
        ("site_code", "site"),
        ("manager", "manager"),
        ("note", "note"),
    ],
)
_centre_list = list_handler(
    budgets.list_cost_centres, CENTRE_COLUMNS, [("status", "status"), ("kind", "kind")]
)
_centre_show = result_handler(budgets.get_cost_centre, positional=("code",), actor=False)
_centre_close = result_handler(budgets.close_cost_centre, positional=("code",))
_centre_reopen = result_handler(budgets.reopen_cost_centre, positional=("code",))
_create = result_handler(budgets.create_budget, [("year", "year"), ("note", "note")])
_list = list_handler(budgets.list_budgets, BUDGET_COLUMNS, [("status", "status")])
_show = document_handler(
    budgets.get_budget,
    positional=("year",),
    exclude=("lines",),
    sections=(("Lines", "lines", LINE_COLUMNS),),
)
_line_set = result_handler(
    budgets.set_line,
    [
        ("year", "year"),
        ("cost_centre_code", "centre"),
        ("category", "category"),
        ("month", "month"),
        ("amount_cents", "amount_cents"),
        ("reason", "reason"),
    ],
)
_line_annual = result_handler(
    budgets.set_annual_line,
    [
        ("year", "year"),
        ("cost_centre_code", "centre"),
        ("category", "category"),
        ("annual_cents", "annual_cents"),
        ("reason", "reason"),
    ],
)
_line_remove = result_handler(
    budgets.remove_line,
    [
        ("year", "year"),
        ("cost_centre_code", "centre"),
        ("category", "category"),
        ("month", "month"),
        ("reason", "reason"),
    ],
)
_approve = result_handler(budgets.approve_budget, positional=("year",))
_lock = result_handler(budgets.lock_budget, positional=("year",))
_actual = result_handler(
    budgets.post_actual,
    [
        ("year", "year"),
        ("cost_centre_code", "centre"),
        ("category", "category"),
        ("month", "month"),
        ("amount_cents", "amount_cents"),
        ("reference", "reference"),
        ("note", "note"),
    ],
)


_actuals = list_handler(
    budgets.list_actuals,
    ACTUAL_COLUMNS,
    [
        ("year", "year"),
        ("cost_centre_code", "centre"),
        ("category", "category"),
        ("month", "month"),
        ("limit", "limit"),
    ],
)
_revisions = list_handler(budgets.list_revisions, REVISION_COLUMNS, positional=("year",))
_REPORT_FILTERS = [
    ("year", "year"),
    ("through_month", "through_month"),
    ("cost_centre_code", "centre"),
    ("category", "category"),
]
_report_variance = report_handler(
    budgets_reports.variance_report,
    VARIANCE_COLUMNS,
    rows_key="rows",
    filters=_REPORT_FILTERS,
)
_report_forecast = report_handler(
    budgets_reports.forecast_report,
    FORECAST_COLUMNS,
    rows_key="rows",
    filters=_REPORT_FILTERS,
)


from frostline.budgets_cli_import import (  # noqa: E402
    _PLAIN_INT,  # noqa: F401
    _read_import_rows,  # noqa: F401
)
from frostline.budgets_cli_import import _import as _import  # noqa: E402, PLC0414
from frostline.budgets_cli_register import (  # noqa: E402
    _register_actuals,
    _register_budget,
    _register_centre,
    _register_reports,
)


def register(subparsers: Any) -> None:
    leaves = group(subparsers, "budgets", "cost centres, annual budgets and actuals")
    _register_centre(leaves)
    _register_budget(leaves)
    _register_actuals(leaves)
    _register_reports(leaves)
