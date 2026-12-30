"""Budget line revisions: the ledger and the line-change machinery.

Split from ``budgets_lines`` (presentation and the line writers);
``budgets_lines`` re-exports these names so callers see one module.
Draft edits are free; once a budget is approved every line change
is a revision: it needs a reason and is recorded in the revision
ledger with the old and new amounts, so the originally approved
plan can always be reconstructed. A locked year's lines never
change.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from frostline import db as db_module
from frostline.budgets_centres import active_centre_row, centre_row
from frostline.budgets_common import Connection, budget_row
from frostline.errors import StateError
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text, require_text


def _record_revision(
    conn: Connection,
    budget_id: int,
    *,
    kind: str,
    centre_code: str = "",
    category: str = "",
    month: int = 0,
    old_amount: int | None = None,
    new_amount: int | None = None,
    reason: str = "",
    actor: str | None = None,
) -> None:
    row = conn.execute(
        "SELECT COALESCE(MAX(revision_no), 0) AS top FROM budget_revisions WHERE budget_id = ?",
        (budget_id,),
    ).fetchone()
    conn.execute(
        "INSERT INTO budget_revisions (budget_id, revision_no, kind, cost_centre_code, "
        "category, month, old_amount_cents, new_amount_cents, reason, actor, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            budget_id,
            int(row["top"]) + 1,
            kind,
            centre_code,
            category,
            month,
            old_amount,
            new_amount,
            reason,
            actor_name(actor),
            now_ts(),
        ),
    )


def _line_change_reason(budget: sqlite3.Row, reason: str) -> str:
    """Guard a line change against the budget's workflow state.

    Draft edits are free; approved changes are revisions and need a
    reason; a locked year never changes.
    """
    if budget["status"] == "locked":
        raise StateError(f"budget {budget['year']} is locked; its lines cannot change")
    if budget["status"] == "approved":
        return require_text(reason, field="revision reason")
    return optional_text(reason, field="revision reason")


@contextmanager
def _line_change(
    conn: Connection,
    year: int,
    cost_centre_code: str,
    reason: str,
    *,
    active_centre: bool,
) -> Iterator[tuple[sqlite3.Row, sqlite3.Row, str]]:
    """One line-change transaction: budget, centre, and judged reason.

    Setting a line needs an active centre; removing one may name a
    closed centre so its history can still be corrected.
    """
    with db_module.transaction(conn):
        budget = budget_row(conn, year)
        clean_reason = _line_change_reason(budget, reason)
        centre = (
            active_centre_row(conn, cost_centre_code)
            if active_centre
            else centre_row(conn, cost_centre_code)
        )
        yield budget, centre, clean_reason


def _apply_line(
    conn: Connection,
    budget: sqlite3.Row,
    centre: sqlite3.Row,
    *,
    category: str,
    month: int,
    amount_cents: int | None,
    reason: str,
    actor: str | None,
) -> bool:
    """Set or remove one monthly line, ledgering the change.

    Returns whether anything actually changed; setting the amount a
    line already has (or removing an absent line) is a quiet no-op
    and writes no revision.
    """
    existing = conn.execute(
        "SELECT id, amount_cents FROM budget_lines WHERE budget_id = ? "
        "AND cost_centre_id = ? AND category = ? AND month = ?",
        (int(budget["id"]), int(centre["id"]), category, month),
    ).fetchone()
    old_amount = int(existing["amount_cents"]) if existing is not None else None
    if old_amount == amount_cents:
        return False
    stamp = now_ts()
    if amount_cents is None:
        conn.execute("DELETE FROM budget_lines WHERE id = ?", (int(existing["id"]),))
        kind = "line_removed"
    elif existing is None:
        conn.execute(
            "INSERT INTO budget_lines (budget_id, cost_centre_id, category, month, "
            "amount_cents, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(budget["id"]), int(centre["id"]), category, month, amount_cents, stamp, stamp),
        )
        kind = "line_set"
    else:
        conn.execute(
            "UPDATE budget_lines SET amount_cents = ?, updated_at = ? WHERE id = ?",
            (amount_cents, stamp, int(existing["id"])),
        )
        kind = "line_set"
    _record_revision(
        conn,
        int(budget["id"]),
        kind=kind,
        centre_code=str(centre["code"]),
        category=category,
        month=month,
        old_amount=old_amount,
        new_amount=amount_cents,
        reason=reason,
        actor=actor,
    )
    return True
