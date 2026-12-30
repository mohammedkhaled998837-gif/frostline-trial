"""Shared base for budget reporting: the YTD cut and summed rows.

Split from ``budgets_reports``, which keeps the variance and
forecast reports and re-exports these names so callers see one
reports module. This module imports nothing from
``budgets_reports``, so either module can be imported first.

Both reports work per cost centre and category over the union of
planned and actual keys, so spend where nothing was budgeted shows
up as its own row instead of vanishing. ``through_month`` is the
year-to-date cut: budget and actuals count months up to and
including it. It defaults to the current month for the current
year and to December for any other year.
"""

from __future__ import annotations

from typing import Any

from frostline.budgets_common import (
    Connection,
    Record,
    budget_row,
    clean_category,
    clean_month,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.timeutil import today_utc
from frostline.validation import require_code


def _through_month(year: int, through_month: int | None) -> int:
    if through_month is not None:
        return clean_month(through_month)
    today = today_utc()
    return today.month if today.year == year else 12


def _rows(
    conn: Connection,
    *,
    year: int,
    through_month: int,
    cost_centre_code: str | None,
    category: str | None,
) -> list[Record]:
    """Planned/actual sums per centre+category, YTD and full year."""
    budget = budget_row(conn, year)
    clauses: list[str] = []
    params: list[Any] = []
    if cost_centre_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(cost_centre_code, field="cost centre code"))
    if category is not None:
        clauses.append("x.category = ?")
        params.append(clean_category(category))
    where = ("WHERE " + " AND ".join(clauses) + " ") if clauses else ""
    sql = (
        "SELECT c.code AS cost_centre_code, x.category AS category, "
        "SUM(CASE WHEN x.kind = 'line' AND x.month <= ? THEN x.amount ELSE 0 END) "
        "AS budget_ytd_cents, "
        "SUM(CASE WHEN x.kind = 'actual' AND x.month <= ? THEN x.amount ELSE 0 END) "
        "AS actual_ytd_cents, "
        "SUM(CASE WHEN x.kind = 'line' THEN x.amount ELSE 0 END) AS budget_year_cents, "
        "SUM(CASE WHEN x.kind = 'actual' THEN x.amount ELSE 0 END) AS actual_year_cents "
        "FROM ("
        "SELECT cost_centre_id, category, month, amount_cents AS amount, 'line' AS kind "
        "FROM budget_lines WHERE budget_id = ? "
        "UNION ALL "
        "SELECT cost_centre_id, category, month, amount_cents, 'actual' "
        "FROM budget_actuals WHERE budget_id = ?"
        ") x JOIN cost_centres c ON c.id = x.cost_centre_id "
        + where
        + "GROUP BY c.code, x.category ORDER BY c.code, x.category"
    )
    rows = conn.execute(
        sql,
        [through_month, through_month, int(budget["id"]), int(budget["id"]), *params],
    ).fetchall()
    return [
        {
            "cost_centre_code": str(row["cost_centre_code"]),
            "category": str(row["category"]),
            "budget_ytd_cents": int(row["budget_ytd_cents"]),
            "actual_ytd_cents": int(row["actual_ytd_cents"]),
            "budget_year_cents": int(row["budget_year_cents"]),
            "actual_year_cents": int(row["actual_year_cents"]),
        }
        for row in rows
    ]


def _report_base(
    conn: Connection,
    *,
    year: int,
    through_month: int | None,
    cost_centre_code: str | None,
    category: str | None,
) -> tuple[Record, int, list[Record]]:
    """Budget header fields, the YTD cut, and the summed rows."""
    require_budgets_schema(conn)
    budget = budget_row(conn, year)
    through = _through_month(int(budget["year"]), through_month)
    rows = _rows(
        conn,
        year=int(budget["year"]),
        through_month=through,
        cost_centre_code=cost_centre_code,
        category=category,
    )
    header = {
        "year": int(budget["year"]),
        "status": str(budget["status"]),
        "through_month": through,
    }
    return header, through, rows
