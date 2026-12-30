"""Budget lines: presentation and the line writers.

Monthly planned lines per cost centre and category, in exact
integer cents. Draft lines are edited freely; once a budget is
approved every line change is a revision: it needs a reason and is
recorded in the revision ledger with the old and new amounts, so
the originally approved plan can always be reconstructed. A locked
year's lines never change. The revision ledger and the line-change
machinery live in ``budgets_line_revisions`` and the writers'
kwargs shapes and argument cleaning in ``budgets_lines_args``;
both are re-exported here. ``budget_dict`` lives here because the
line writers return it; ``budgets`` re-exports the public names.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from frostline.budgets_common import (
    MAX_AMOUNT_CENTS,
    Connection,
    Record,
    budget_row,
    clean_category,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.errors import NotFoundError
from frostline.render import row_to_dict
from frostline.validation import require_int_range

if TYPE_CHECKING:
    from typing_extensions import Unpack


def _lines_for(conn: Connection, budget_id: int) -> list[Record]:
    rows = conn.execute(
        "SELECT l.*, c.code AS cost_centre_code FROM budget_lines l "
        "JOIN cost_centres c ON c.id = l.cost_centre_id "
        "WHERE l.budget_id = ? ORDER BY c.code, l.category, l.month",
        (budget_id,),
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def budget_dict(conn: Connection, row: sqlite3.Row, *, detail: bool = False) -> Record:
    record = row_to_dict(row)
    totals = conn.execute(
        "SELECT COUNT(*) AS line_count, COALESCE(SUM(amount_cents), 0) AS planned_cents "
        "FROM budget_lines WHERE budget_id = ?",
        (int(row["id"]),),
    ).fetchone()
    actuals = conn.execute(
        "SELECT COUNT(*) AS actual_count, COALESCE(SUM(amount_cents), 0) AS actual_cents "
        "FROM budget_actuals WHERE budget_id = ?",
        (int(row["id"]),),
    ).fetchone()
    record["line_count"] = int(totals["line_count"])
    record["planned_cents"] = int(totals["planned_cents"])
    record["actual_count"] = int(actuals["actual_count"])
    record["actual_cents"] = int(actuals["actual_cents"])
    if detail:
        record["lines"] = _lines_for(conn, int(row["id"]))
    return record


def set_line(conn: Connection, **kwargs: Unpack[SetLineKwargs]) -> Record:
    """Plan one month's amount for a centre/category, in exact cents."""
    args = _clean_line_args(conn, kwargs)
    amount = require_int_range(
        kwargs["amount_cents"], field="amount cents", minimum=0, maximum=MAX_AMOUNT_CENTS
    )
    with _line_change(conn, args.year, args.cost_centre_code, args.reason, active_centre=True) as (
        budget,
        centre,
        clean_reason,
    ):
        changed = _apply_line(
            conn,
            budget,
            centre,
            category=args.category_code,
            month=args.month_no,
            amount_cents=amount,
            reason=clean_reason,
            actor=args.actor,
        )
        if changed:
            _audit_line(
                conn,
                args.actor,
                "budget.line.set",
                budget,
                centre,
                args.category_code,
                month=args.month_no,
                amount_cents=amount,
            )
        return budget_dict(conn, budget_row(conn, int(budget["year"])), detail=True)


def set_annual_line(conn: Connection, **kwargs: Unpack[AnnualLineKwargs]) -> Record:
    """Spread an annual amount over the twelve months, exactly.

    The remainder cents land one each on the earliest months, so the
    monthly lines always sum back to the annual figure to the cent.
    """
    require_budgets_schema(conn)
    category_code = clean_category(kwargs["category"])
    annual = require_int_range(
        kwargs["annual_cents"], field="annual cents", minimum=0, maximum=MAX_AMOUNT_CENTS
    )
    base, remainder = divmod(annual, 12)
    months = [base + (1 if index < remainder else 0) for index in range(12)]
    actor = kwargs.get("actor")
    with _line_change(
        conn,
        kwargs["year"],
        kwargs["cost_centre_code"],
        kwargs.get("reason", ""),
        active_centre=True,
    ) as (budget, centre, clean_reason):
        changed = 0
        for index, amount in enumerate(months, start=1):
            if _apply_line(
                conn,
                budget,
                centre,
                category=category_code,
                month=index,
                amount_cents=amount,
                reason=clean_reason,
                actor=actor,
            ):
                changed += 1
        if changed:
            _audit_line(
                conn,
                actor,
                "budget.line.set_annual",
                budget,
                centre,
                category_code,
                annual_cents=annual,
                months_changed=changed,
            )
        return {
            "year": int(budget["year"]),
            "cost_centre_code": str(centre["code"]),
            "category": category_code,
            "annual_cents": annual,
            "monthly_cents": months,
            "months_changed": changed,
        }


def remove_line(conn: Connection, **kwargs: Unpack[LineKwargs]) -> Record:
    """Remove one monthly line (a revision once the budget is approved)."""
    args = _clean_line_args(conn, kwargs)
    with _line_change(conn, args.year, args.cost_centre_code, args.reason, active_centre=False) as (
        budget,
        centre,
        clean_reason,
    ):
        existing = conn.execute(
            "SELECT id FROM budget_lines WHERE budget_id = ? AND cost_centre_id = ? "
            "AND category = ? AND month = ?",
            (int(budget["id"]), int(centre["id"]), args.category_code, args.month_no),
        ).fetchone()
        if existing is None:
            raise NotFoundError(
                "budget line",
                f"{budget['year']} {centre['code']} {args.category_code} month {args.month_no}",
            )
        _apply_line(
            conn,
            budget,
            centre,
            category=args.category_code,
            month=args.month_no,
            amount_cents=None,
            reason=clean_reason,
            actor=args.actor,
        )
        _audit_line(
            conn,
            args.actor,
            "budget.line.remove",
            budget,
            centre,
            args.category_code,
            month=args.month_no,
        )
        return budget_dict(conn, budget_row(conn, int(budget["year"])), detail=True)


# The writers' kwargs shapes and argument cleaning live in
# budgets_lines_args and the revision ledger and line-change
# machinery in budgets_line_revisions (split for size); both are
# re-exported here so callers see one budgets_lines module. The
# writers above resolve ``_clean_line_args``, ``_audit_line``,
# ``_line_change`` and ``_apply_line`` from these names at call
# time, so these imports must stay below the writer definitions.
from frostline.budgets_line_revisions import (  # noqa: E402
    _apply_line,
    _line_change,
    _line_change_reason,  # noqa: F401
)
from frostline.budgets_line_revisions import _record_revision as _record_revision  # noqa: E402, PLC0414
from frostline.budgets_lines_args import (  # noqa: E402
    AnnualLineKwargs,
    LineKwargs,
    SetLineKwargs,
    _AnnualRequired,  # noqa: F401
    _audit_line,
    _clean_line_args,
    _LineArgs,  # noqa: F401
    _LineBase,  # noqa: F401
    _MonthlyRequired,  # noqa: F401
)
