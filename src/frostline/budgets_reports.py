"""Budget reporting: variance against plan and run-rate forecast.

Both reports work per cost centre and category over the union of
planned and actual keys, so spend where nothing was budgeted shows
up as its own row instead of vanishing. ``through_month`` is the
year-to-date cut: budget and actuals count months up to and
including it. It defaults to the current month for the current
year and to December for any other year.

Variance is ``budget - actual`` in exact cents (positive is under
plan) and in basis points of the budget, ``None`` when nothing was
budgeted -- an unbudgeted spend has no meaningful percentage.

The forecast is a plain run rate: year-to-date actuals scaled to
twelve months, rounded half-up once. It assumes the rest of the
year spends like the part already gone, which is exactly the
assumption an operator wants challenged, so the report names it.
"""

from __future__ import annotations

from frostline.budgets_common import Connection, Record

__all__ = ["forecast_report", "variance_report"]


def _round_half_up(numerator: int, denominator: int) -> int:
    """Round numerator/denominator to the nearest integer, halves up.

    Works for negative numerators too: -2.5 rounds to -2 (toward
    positive infinity on the tie), matching the usual half-up rule.
    """
    quotient, remainder = divmod(numerator, denominator)
    if remainder * 2 >= denominator:
        quotient += 1
    return quotient


def _totals(rows: list[Record], fields: tuple[str, ...]) -> Record:
    return {field: sum(int(row[field]) for row in rows) for field in fields}


def variance_report(
    conn: Connection,
    *,
    year: int,
    through_month: int | None = None,
    cost_centre_code: str | None = None,
    category: str | None = None,
) -> Record:
    """Budget vs actual year-to-date, per centre and category."""
    header, _through, rows = _report_base(
        conn,
        year=year,
        through_month=through_month,
        cost_centre_code=cost_centre_code,
        category=category,
    )
    for row in rows:
        variance = int(row["budget_ytd_cents"]) - int(row["actual_ytd_cents"])
        row["variance_cents"] = variance
        row["variance_bp"] = (
            _round_half_up(variance * 10000, int(row["budget_ytd_cents"]))
            if int(row["budget_ytd_cents"]) > 0
            else None
        )
        row["remaining_year_cents"] = int(row["budget_year_cents"]) - int(row["actual_year_cents"])
    totals = _totals(
        rows,
        (
            "budget_ytd_cents",
            "actual_ytd_cents",
            "budget_year_cents",
            "actual_year_cents",
            "variance_cents",
            "remaining_year_cents",
        ),
    )
    totals["variance_bp"] = (
        _round_half_up(int(totals["variance_cents"]) * 10000, int(totals["budget_ytd_cents"]))
        if int(totals["budget_ytd_cents"]) > 0
        else None
    )
    by_centre: dict[str, Record] = {}
    for row in rows:
        bucket = by_centre.setdefault(
            str(row["cost_centre_code"]),
            {
                "cost_centre_code": str(row["cost_centre_code"]),
                "budget_ytd_cents": 0,
                "actual_ytd_cents": 0,
                "variance_cents": 0,
                "budget_year_cents": 0,
                "actual_year_cents": 0,
            },
        )
        for field in (
            "budget_ytd_cents",
            "actual_ytd_cents",
            "variance_cents",
            "budget_year_cents",
            "actual_year_cents",
        ):
            bucket[field] = int(bucket[field]) + int(row[field])
    return {
        **header,
        "rows": rows,
        "by_cost_centre": [by_centre[code] for code in sorted(by_centre)],
        "totals": totals,
    }


def forecast_report(
    conn: Connection,
    *,
    year: int,
    through_month: int | None = None,
    cost_centre_code: str | None = None,
    category: str | None = None,
) -> Record:
    """Run-rate forecast to year end, per centre and category.

    ``forecast_year_cents`` scales year-to-date actuals to twelve
    months; at ``through_month=12`` it is the actual itself.
    ``forecast_variance_cents`` is the full-year budget minus that
    forecast, so a negative figure is a projected overspend.
    """
    header, through, rows = _report_base(
        conn,
        year=year,
        through_month=through_month,
        cost_centre_code=cost_centre_code,
        category=category,
    )
    forecast_rows: list[Record] = []
    for row in rows:
        forecast = _round_half_up(int(row["actual_ytd_cents"]) * 12, through)
        forecast_rows.append(
            {
                "cost_centre_code": row["cost_centre_code"],
                "category": row["category"],
                "actual_ytd_cents": row["actual_ytd_cents"],
                "monthly_run_rate_cents": _round_half_up(int(row["actual_ytd_cents"]), through),
                "forecast_year_cents": forecast,
                "budget_year_cents": row["budget_year_cents"],
                "forecast_variance_cents": int(row["budget_year_cents"]) - forecast,
            }
        )
    totals = _totals(
        forecast_rows,
        ("actual_ytd_cents", "forecast_year_cents", "budget_year_cents", "forecast_variance_cents"),
    )
    return {
        **header,
        "method": "run_rate",
        "rows": forecast_rows,
        "totals": totals,
    }


# The shared report base lives in ``budgets_reports_base`` (split
# for size); re-exported here so existing imports keep working.
# The reports above resolve ``_report_base`` from this name at
# call time.
from frostline.budgets_reports_base import (  # noqa: E402
    _report_base,
    _rows,  # noqa: F401
    _through_month,  # noqa: F401
)
