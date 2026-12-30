"""Budget actuals: the append-only ledger of posted spend.

Actuals post only against an approved, unlocked budget, in signed
exact cents: a supplier credit is a negative posting, never an
edit of the original entry. A non-empty reference is unique per
budget year, so importing the same file twice skips the rows it
already posted instead of double-counting them.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.budgets_centres import active_centre_row
from frostline.budgets_common import (
    Connection,
    Record,
    audit_budget,
    budget_row,
    clean_category,
    clean_month,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.errors import ConflictError
from frostline.render import row_to_dict
from frostline.validation import capped_limit, require_code

__all__ = ["import_actuals", "list_actuals", "post_actual"]


def _actual_dict(row: sqlite3.Row) -> Record:
    return row_to_dict(row)


_ACTUAL_SELECT = (
    "SELECT a.*, b.year AS year, c.code AS cost_centre_code FROM budget_actuals a "
    "JOIN budgets b ON b.id = a.budget_id "
    "JOIN cost_centres c ON c.id = a.cost_centre_id "
)


def post_actual(
    conn: Connection,
    *,
    year: int,
    cost_centre_code: str,
    category: str,
    month: int,
    amount_cents: int,
    reference: str = "",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Post one actual (signed cents) against an approved budget."""
    require_budgets_schema(conn)
    clean_category, clean_month, amount, clean_reference, clean_note = _clean_actual(
        category=category,
        month=month,
        amount_cents=amount_cents,
        reference=reference,
        note=note,
    )
    with db_module.transaction(conn):
        budget = _posting_budget(conn, year)
        centre = active_centre_row(conn, cost_centre_code)
        if clean_reference:
            existing = conn.execute(
                "SELECT id FROM budget_actuals WHERE budget_id = ? AND reference = ?",
                (int(budget["id"]), clean_reference),
            ).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"reference {clean_reference} is already posted in {budget['year']}"
                )
        actual_id = _insert_actual(
            conn,
            budget,
            centre,
            category=clean_category,
            month=clean_month,
            amount_cents=amount,
            source="manual",
            reference=clean_reference,
            note=clean_note,
        )
        audit_budget(
            conn,
            actor,
            "budget.actual.post",
            "budget",
            int(budget["year"]),
            {
                "cost_centre": str(centre["code"]),
                "category": clean_category,
                "month": clean_month,
                "amount_cents": amount,
                "reference": clean_reference,
            },
        )
        row = conn.execute(_ACTUAL_SELECT + "WHERE a.id = ?", (actual_id,)).fetchone()
        return _actual_dict(row)


def list_actuals(
    conn: Connection,
    *,
    year: int,
    cost_centre_code: str | None = None,
    category: str | None = None,
    month: int | None = None,
    limit: int = 1000,
) -> list[Record]:
    """Actual postings for a year, oldest first."""
    require_budgets_schema(conn)
    budget = budget_row(conn, year)
    clauses = ["a.budget_id = ?"]
    params: list[Any] = [int(budget["id"])]
    if cost_centre_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(cost_centre_code, field="cost centre code"))
    if category is not None:
        clauses.append("a.category = ?")
        params.append(clean_category(category))
    if month is not None:
        clauses.append("a.month = ?")
        params.append(clean_month(month))
    params.append(capped_limit(limit))
    rows = conn.execute(
        _ACTUAL_SELECT + "WHERE " + " AND ".join(clauses) + " ORDER BY a.month, a.id LIMIT ?",
        params,
    ).fetchall()
    return [_actual_dict(row) for row in rows]


# Posting validation/insertion and the bulk import live in
# ``budgets_actuals_posting`` (split for size); re-exported here so
# callers see one budgets actuals module. ``post_actual`` above
# resolves the private helpers from these names at call time.
from frostline.budgets_actuals_posting import (  # noqa: E402
    _clean_actual,
    _insert_actual,
    _posting_budget,
    import_actuals,
)
