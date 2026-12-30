"""Read-only listing face of the shared charge-once links.

Split from ``billing_charge_links``: that module keeps the claim
and release mechanics that mutate links, while the billed-listing
query every charge domain exposes alike and the unbilled-charge
aging buckets the billing reports share live here.
``billing_charge_links`` re-exports these names, so existing
imports keep working.
"""

from __future__ import annotations

import sqlite3
from typing import Any, TypedDict

from frostline.billing_rates import get_customer
from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.validation import require_text, where_clause


class BilledLinksKwargs(TypedDict, total=False):
    """The billed-listing filters every charge domain exposes alike."""

    invoice_number: str | None
    customer_code: str | None
    include_released: bool


def billed_charge_links(
    conn: sqlite3.Connection,
    *,
    select_sql: str,
    from_sql: str,
    customer_clause: str,
    invoice_number: str | None = None,
    customer_code: str | None = None,
    include_released: bool = False,
) -> list[dict[str, Any]]:
    """Charge-once links, newest claim first, for operator inspection.

    The read-only face shared by the tempering, detention, and
    shortfall billed listings: each domain supplies its fixed
    SELECT/FROM fragments (code, never operator input) and the
    clause naming whose customer the filter matches -- the
    invoice's customer for detention/shortfall, the job's for
    tempering. Filters, ordering, and the ``charge_display`` /
    ``active`` presentation live here so the listings cannot drift.
    The caller checks its schema is present before delegating.
    """
    if not isinstance(include_released, bool):
        raise ValidationError(f"include_released must be true or false, got {include_released!r}")
    clauses: list[str] = []
    params: list[object] = []
    if not include_released:
        clauses.append("links.released_at = ''")
    if invoice_number is not None:
        clauses.append("invoices.number = ?")
        params.append(require_text(invoice_number, field="invoice number", max_length=32).upper())
    if customer_code is not None:
        clauses.append(customer_clause)
        params.append(int(get_customer(conn, customer_code)["id"]))
    where = where_clause(clauses)
    rows = conn.execute(
        f"{select_sql} {from_sql} {where} ORDER BY links.id DESC",
        params,
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        entry = {key: row[key] for key in row.keys()}  # noqa: SIM118 - sqlite Row
        entry["charge_display"] = format_money(int(row["charge_cents"]))
        entry["active"] = row["released_at"] == ""
        result.append(entry)
    return result


class Aging:
    """Unbilled-charge aging buckets shared by the billing reports.

    Whole days old, floored at zero by callers: ``0-7``, ``8-30``,
    ``31-90``, ``90+``, counting charges and summing their cents.
    """

    def __init__(self) -> None:
        self.buckets = {"0-7": 0, "8-30": 0, "31-90": 0, "90+": 0}
        self.bucket_cents = {"0-7": 0, "8-30": 0, "31-90": 0, "90+": 0}

    def add(self, age_days: int, charge_cents: int) -> None:
        bucket = (
            "0-7"
            if age_days <= 7
            else "8-30"
            if age_days <= 30
            else "31-90"
            if age_days <= 90
            else "90+"
        )
        self.buckets[bucket] += 1
        self.bucket_cents[bucket] += charge_cents
