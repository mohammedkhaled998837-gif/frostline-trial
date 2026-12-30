"""Annual budgets: monthly lines, approval workflow, revision ledger.

A budget year moves ``draft -> approved -> locked``. Draft lines are
edited freely; approval requires at least one planned line and from
then on every line change is a revision: it needs a reason and is
recorded in the revision ledger with the old and new amounts, so
the originally approved plan can always be reconstructed. Locking
closes the year for good: no line changes, no further actuals.

Cost centres live in ``budgets_centres``, lines and the revision
ledger in ``budgets_lines``, actual postings in ``budgets_actuals``,
and variance/forecast reporting in ``budgets_reports``; the public
names are re-exported here so callers have one import. All money is
exact integer cents.
"""

from __future__ import annotations

from typing import Any

from frostline import db as db_module
from frostline.budgets_actuals import import_actuals, list_actuals, post_actual
from frostline.budgets_centres import (
    centre_dict,
    centre_row,
    close_cost_centre,
    create_cost_centre,
    get_cost_centre,
    list_cost_centres,
    reopen_cost_centre,
)
from frostline.budgets_common import (
    BUDGET_STATUSES,
    CENTRE_KINDS,
    CENTRE_STATUSES,
    Connection,
    Record,
    audit_budget,
    budget_row,
    clean_year,
)
from frostline.budgets_lines import (
    _record_revision,
    budget_dict,
    remove_line,
    set_annual_line,
    set_line,
)
from frostline.budgets_schema import require_budgets_schema
from frostline.errors import ConflictError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text, require_choice

__all__ = [
    "BUDGET_STATUSES",
    "CENTRE_KINDS",
    "CENTRE_STATUSES",
    "approve_budget",
    "budget_dict",
    "budget_row",
    "centre_dict",
    "centre_row",
    "close_cost_centre",
    "create_budget",
    "create_cost_centre",
    "get_budget",
    "get_cost_centre",
    "import_actuals",
    "list_actuals",
    "list_budgets",
    "list_cost_centres",
    "list_revisions",
    "lock_budget",
    "post_actual",
    "remove_line",
    "reopen_cost_centre",
    "set_annual_line",
    "set_line",
]


def create_budget(
    conn: Connection, *, year: int, note: str = "", actor: str | None = None
) -> Record:
    """Open the (single) budget for a calendar year, in draft."""
    require_budgets_schema(conn)
    year_value = clean_year(year)
    clean_note = optional_text(note, field="note")
    stamp = now_ts()
    with db_module.transaction(conn):
        existing = conn.execute("SELECT id FROM budgets WHERE year = ?", (year_value,)).fetchone()
        if existing is not None:
            raise ConflictError(f"a budget for {year_value} already exists")
        conn.execute(
            "INSERT INTO budgets (year, note, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (year_value, clean_note, stamp, stamp),
        )
        audit_budget(conn, actor, "budget.create", "budget", year_value, {})
        return budget_dict(conn, budget_row(conn, year_value), detail=True)


def get_budget(conn: Connection, year: int) -> Record:
    require_budgets_schema(conn)
    return budget_dict(conn, budget_row(conn, year), detail=True)


def list_budgets(conn: Connection, *, status: str | None = None) -> list[Record]:
    require_budgets_schema(conn)
    params: list[Any] = []
    sql = "SELECT * FROM budgets "
    if status is not None:
        sql += "WHERE status = ? "
        params.append(require_choice(status, BUDGET_STATUSES, field="budget status"))
    rows = conn.execute(sql + "ORDER BY year", params).fetchall()
    return [budget_dict(conn, row) for row in rows]


def _transition(conn: Connection, year: int, *, target: str, actor: str | None) -> Record:
    require_budgets_schema(conn)
    with db_module.transaction(conn):
        budget = budget_row(conn, year)
        expected = "draft" if target == "approved" else "approved"
        if budget["status"] != expected:
            raise StateError(
                f"budget {budget['year']} is {budget['status']}; "
                f"only a {expected} budget can become {target}"
            )
        if target == "approved":
            lines = conn.execute(
                "SELECT COUNT(*) AS n FROM budget_lines WHERE budget_id = ?",
                (int(budget["id"]),),
            ).fetchone()
            if int(lines["n"]) == 0:
                raise StateError(
                    f"budget {budget['year']} has no lines; plan something before approving"
                )
        stamp = now_ts()
        stamp_column = "approved_at" if target == "approved" else "locked_at"
        by_column = "approved_by" if target == "approved" else "locked_by"
        cursor = conn.execute(
            f"UPDATE budgets SET status = ?, {stamp_column} = ?, {by_column} = ?, "  # noqa: S608
            "updated_at = ? WHERE id = ? AND status = ?",
            (target, stamp, actor_name(actor), stamp, int(budget["id"]), expected),
        )
        if cursor.rowcount != 1:
            raise StateError(f"budget {budget['year']} changed state concurrently")
        _record_revision(conn, int(budget["id"]), kind=target, actor=actor)
        audit_budget(conn, actor, f"budget.{target}", "budget", int(budget["year"]), {})
        return budget_dict(conn, budget_row(conn, int(budget["year"])), detail=True)


def approve_budget(conn: Connection, year: int, *, actor: str | None = None) -> Record:
    """Approve a draft budget; later line changes become revisions."""
    return _transition(conn, year, target="approved", actor=actor)


def lock_budget(conn: Connection, year: int, *, actor: str | None = None) -> Record:
    """Lock an approved budget, closing the year terminally."""
    return _transition(conn, year, target="locked", actor=actor)


def list_revisions(conn: Connection, year: int) -> list[Record]:
    """The ordered revision ledger for one budget year."""
    require_budgets_schema(conn)
    budget = budget_row(conn, year)
    rows = conn.execute(
        "SELECT * FROM budget_revisions WHERE budget_id = ? ORDER BY revision_no",
        (int(budget["id"]),),
    ).fetchall()
    return [row_to_dict(row) for row in rows]
