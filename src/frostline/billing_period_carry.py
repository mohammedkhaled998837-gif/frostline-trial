"""Which billing period a settled charge belongs to.

Shared by tempering and detention selection so the two cannot drift
apart: a charge belongs to the period containing its own day, and it
carries forward to a later invoice only when its day lies inside a
period already invoiced for that customer on a non-void invoice
(late paperwork typed into a billed period, which that invoice can
no longer price). A charge from an older period that was never
invoiced does not leak into a later invoice; it waits for its own
period to be billed. The billed-period test is the same one
``orders_shipping.ship_order`` uses to refuse a shipping fee that
would never be billed.
"""

from __future__ import annotations

from datetime import date

from frostline.timeutil import format_date


def append_charge_period_clause(
    clauses: list[str],
    params: list[object],
    day_expr: str,
    customer_expr: str,
    *,
    period_start: date | None,
    period_end: date | None,
) -> None:
    """Append the period clause and its params to a selection query.

    ``day_expr`` is the charge's own day and ``customer_expr`` the
    customer who pays it; both are fixed SQL fragments from the
    calling domain, never operator input. With no period at all
    (the unbilled reports) every settled charge is selected.
    """
    own: list[str] = []
    if period_end is not None:
        own.append(f"{day_expr} <= ?")
        params.append(format_date(period_end))
    if period_start is not None:
        own.append(
            f"({day_expr} >= ? OR EXISTS ("  # noqa: S608 - fixed fragments
            "SELECT 1 FROM invoices billed "
            f"WHERE billed.customer_id = {customer_expr} "
            "AND billed.status != 'void' "
            "AND billed.period_start != '' "
            f"AND billed.period_start <= {day_expr} "
            f"AND billed.period_end >= {day_expr}))"
        )
        params.append(format_date(period_start))
    if own:
        clauses.append(" AND ".join(own))
