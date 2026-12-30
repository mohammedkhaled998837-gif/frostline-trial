"""Budget line writer arguments: kwargs shapes and cleaning.

Split from ``budgets_lines`` (presentation and the line writers);
``budgets_lines`` re-exports these names so callers see one module.
This module imports nothing from ``budgets_lines``, so either
module can be imported first.
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple, TypedDict

from frostline.budgets_common import Connection, audit_budget, clean_category, clean_month
from frostline.budgets_schema import require_budgets_schema


class _LineBase(TypedDict):
    year: int
    cost_centre_code: str
    category: str


class _MonthlyRequired(_LineBase):
    month: int


class LineKwargs(_MonthlyRequired, total=False):
    reason: str
    actor: str | None


class SetLineKwargs(LineKwargs):
    amount_cents: int


class _AnnualRequired(_LineBase):
    annual_cents: int


class AnnualLineKwargs(_AnnualRequired, total=False):
    reason: str
    actor: str | None


class _LineArgs(NamedTuple):
    year: int
    cost_centre_code: str
    category_code: str
    month_no: int
    reason: str
    actor: str | None


def _clean_line_args(conn: Connection, kwargs: LineKwargs) -> _LineArgs:
    """Schema guard plus cleaned category/month for a line writer."""
    require_budgets_schema(conn)
    return _LineArgs(
        year=kwargs["year"],
        cost_centre_code=kwargs["cost_centre_code"],
        category_code=clean_category(kwargs["category"]),
        month_no=clean_month(kwargs["month"]),
        reason=kwargs.get("reason", ""),
        actor=kwargs.get("actor"),
    )


def _audit_line(  # noqa: PLR0917 - mirrors audit_budget's shape
    conn: Connection,
    actor: str | None,
    action: str,
    budget: sqlite3.Row,
    centre: sqlite3.Row,
    category_code: str,
    **extra: object,
) -> None:
    audit_budget(
        conn,
        actor,
        action,
        "budget",
        int(budget["year"]),
        {"cost_centre": str(centre["code"]), "category": category_code, **extra},
    )
