"""Tax reporting from issued invoices.

The report reads the snapshotted ``invoice_tax_lines`` breakdown, so
it shows the jurisdiction and rate that actually priced each invoice
even after rules change. Invoices taxed at the rate-card rate (no
customer profile) have no breakdown; their tax is reported as one
unassigned total so the report always reconciles to the tax on
issued invoices in the period instead of quietly dropping it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.billing_void_dates import INVOICE_VOIDED_AT_SQL
from frostline.money import format_money
from frostline.tax_schema import require_tax_schema
from frostline.timeutil import format_date
from frostline.validation import require_code, require_period, where_clause

# Drafts are not yet tax documents. A dated void was issued, so it
# stays in its issue period and reverses in its void period (older
# voids take the date from their audit void line); a void with no
# recorded date has no reversal period and stays excluded.
ISSUED_STATUSES = ("issued", "paid", "overdue")


def tax_report(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
    jurisdiction_code: str | None = None,
) -> dict[str, Any]:
    """Issued-invoice tax by jurisdiction and charge kind for a period.

    Period membership is the issue date: tax is recognized when the
    invoice is issued, not over the service period it covers, and a
    void reverses it in the void period instead of restating the
    issue period.
    ``rows`` group the snapshotted breakdown; ``unassigned_tax_cents``
    is tax on issued invoices priced at the rate-card rate, which
    has no jurisdiction split. With ``jurisdiction_code`` the rows
    narrow to that jurisdiction and the unassigned total is omitted
    from the grand total, since none of it belongs there.
    """
    require_tax_schema(conn)
    start, end = require_period(period_start, period_end)
    jurisdiction = (
        require_code(jurisdiction_code, field="jurisdiction code")
        if jurisdiction_code is not None
        else None
    )
    events = (
        (
            "(invoices.status IN ('issued', 'paid', 'overdue') "
            f"OR (invoices.status = 'void' AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL "
            "AND invoices.issued_at != '')) "
            "AND substr(invoices.issued_at, 1, 10) BETWEEN ? AND ?",
            1,
        ),
        (
            "invoices.status = 'void' AND invoices.issued_at != '' "
            f"AND substr(({INVOICE_VOIDED_AT_SQL}), 1, 10) BETWEEN ? AND ?",
            -1,
        ),
    )
    merged: dict[tuple[str, str], dict[str, int]] = {}
    unassigned_invoices = 0
    unassigned_tax = 0
    for where, sign in events:
        params: list[object] = [format_date(start), format_date(end)]
        jurisdiction_clause = ""
        if jurisdiction is not None:
            jurisdiction_clause = "AND invoice_tax_lines.jurisdiction_code = ? "
            params.append(jurisdiction)
        for row in conn.execute(
            "SELECT invoice_tax_lines.jurisdiction_code, "  # noqa: S608
            "invoice_tax_lines.charge_kind, "
            "COUNT(DISTINCT invoice_tax_lines.invoice_id) AS invoices, "
            "SUM(invoice_tax_lines.taxable_cents) AS taxable_cents, "
            "SUM(invoice_tax_lines.tax_cents) AS tax_cents "
            "FROM invoice_tax_lines "
            "JOIN invoices ON invoices.id = invoice_tax_lines.invoice_id "
            f"WHERE {where} {jurisdiction_clause}"
            "GROUP BY invoice_tax_lines.jurisdiction_code, "
            "invoice_tax_lines.charge_kind",
            params,
        ):
            entry = merged.setdefault(
                (str(row["jurisdiction_code"]), str(row["charge_kind"])),
                {"invoices": 0, "taxable_cents": 0, "tax_cents": 0},
            )
            entry["invoices"] += sign * int(row["invoices"])
            entry["taxable_cents"] += sign * int(row["taxable_cents"])
            entry["tax_cents"] += sign * int(row["tax_cents"])
        unassigned = conn.execute(
            "SELECT COUNT(*) AS invoices, "  # noqa: S608
            "COALESCE(SUM(invoices.tax_cents), 0) AS tax_cents "
            f"FROM invoices WHERE {where} "
            "AND NOT EXISTS (SELECT 1 FROM invoice_tax_lines "
            "WHERE invoice_tax_lines.invoice_id = invoices.id)",
            [format_date(start), format_date(end)],
        ).fetchone()
        unassigned_invoices += sign * int(unassigned["invoices"])
        unassigned_tax += sign * int(unassigned["tax_cents"])
    report_rows: list[dict[str, Any]] = [
        {
            "jurisdiction_code": jurisdiction_code,
            "charge_kind": charge_kind,
            "invoices": entry["invoices"],
            "taxable_cents": entry["taxable_cents"],
            "tax_cents": entry["tax_cents"],
            "taxable_display": format_money(entry["taxable_cents"]),
            "tax_display": format_money(entry["tax_cents"]),
        }
        for (jurisdiction_code, charge_kind), entry in sorted(merged.items())
    ]
    breakdown_tax = sum(int(row["tax_cents"]) for row in report_rows)
    total_tax = breakdown_tax + (0 if jurisdiction is not None else unassigned_tax)
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "jurisdiction_code": jurisdiction,
        "rows": report_rows,
        "breakdown_tax_cents": breakdown_tax,
        "unassigned_invoices": unassigned_invoices,
        "unassigned_tax_cents": unassigned_tax,
        "unassigned_tax_display": format_money(unassigned_tax),
        "total_tax_cents": total_tax,
        "total_tax_display": format_money(total_tax),
    }


def list_profiles(
    conn: sqlite3.Connection, *, jurisdiction_code: str | None = None
) -> list[dict[str, Any]]:
    """Customer tax profiles by customer code, optionally per jurisdiction."""
    require_tax_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if jurisdiction_code is not None:
        clauses.append("tax_jurisdictions.code = ?")
        params.append(require_code(jurisdiction_code, field="jurisdiction code"))
    where = where_clause(clauses)
    rows = conn.execute(
        "SELECT customers.code AS customer_code, "  # noqa: S608
        "tax_jurisdictions.code AS jurisdiction_code, "
        "customer_tax_profiles.exempt, "
        "customer_tax_profiles.exemption_certificate, "
        "customer_tax_profiles.exemption_expires_on, "
        "customer_tax_profiles.note, customer_tax_profiles.updated_at "
        "FROM customer_tax_profiles "
        "JOIN customers ON customers.id = customer_tax_profiles.customer_id "
        "JOIN tax_jurisdictions "
        "ON tax_jurisdictions.id = customer_tax_profiles.jurisdiction_id "
        f"{where} ORDER BY customers.code",
        params,
    ).fetchall()
    return [
        {
            "customer_code": str(row["customer_code"]),
            "jurisdiction_code": str(row["jurisdiction_code"]),
            "exempt": bool(row["exempt"]),
            "exemption_certificate": str(row["exemption_certificate"]),
            "exemption_expires_on": str(row["exemption_expires_on"]),
            "note": str(row["note"]),
            "updated_at": str(row["updated_at"]),
        }
        for row in rows
    ]
