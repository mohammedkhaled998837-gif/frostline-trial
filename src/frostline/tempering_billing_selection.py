"""Billable tempering job selection: which jobs may be charged.

Split from ``tempering_billing``: that module keeps the charge
lines, the operator preview, and the unbilled aging report, while
the billable predicate, the row selection behind them, and the
per-job invoice line shaping live here. ``tempering_billing``
re-exports these names, so existing imports keep working.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.timeutil import format_date

# A job counts as billed while it holds an unreleased link to an
# invoice that is not void. The void case is deliberately billable
# again; every other status (draft included) holds the claim, since
# the draft already prices the job.
_BILLABLE = """
    jobs.status = 'completed'
    AND jobs.charge_cents > 0
    AND NOT EXISTS (
        SELECT 1 FROM tempering_job_billing links
        JOIN invoices ON invoices.id = links.invoice_id
        WHERE links.job_id = jobs.id
          AND links.released_at = ''
          AND invoices.status != 'void'
    )
"""


def _job_line(row: sqlite3.Row) -> dict[str, Any]:
    """One invoice line per job: qty 1, the exact charge as unit price.

    The charge is units x rate x started hours, which does not
    factor back into an exact per-unit price, so the line prices
    the job as a whole and the description carries the arithmetic.
    """
    charge = int(row["charge_cents"])
    kind_label = "Blast-freeze" if row["kind"] == "blast_freeze" else "Tempering"
    return {
        "kind": "tempering",
        "description": (
            f"{kind_label} job {row['number']} "
            f"({row['total_units']} units, finished {str(row['finished_at'])[:10]})"
        ),
        "qty_units": 1,
        "unit_cents": charge,
        "amount_cents": charge,
    }


def _billable_rows(
    conn: sqlite3.Connection,
    *,
    customer_id: int | None,
    period_start: date | None,
    period_end: date | None,
) -> list[sqlite3.Row]:
    clauses = [_BILLABLE]
    params: list[object] = []
    if customer_id is not None:
        clauses.append("jobs.customer_id = ?")
        params.append(customer_id)
    # No period-start floor: a job finished in an already-billed
    # period (late paperwork) carries forward to the next invoice
    # instead of being stranded unbilled; the claim link still
    # charges it exactly once.
    if period_end is not None:
        clauses.append("substr(jobs.finished_at, 1, 10) <= ?")
        params.append(format_date(period_end))
    return list(
        conn.execute(
            "SELECT jobs.id, jobs.number, jobs.kind, jobs.customer_id, "  # noqa: S608
            "jobs.finished_at, jobs.charge_cents, "
            "customers.code AS customer_code, "
            "COALESCE((SELECT SUM(units) FROM tempering_job_lines "
            "WHERE job_id = jobs.id), 0) AS total_units "
            "FROM tempering_jobs jobs "
            "JOIN customers ON customers.id = jobs.customer_id "
            f"WHERE {' AND '.join(clauses)} "  # fixed clauses, bound params
            "ORDER BY jobs.finished_at, jobs.id",
            params,
        )
    )
