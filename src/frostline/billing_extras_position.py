"""What a customer really owes once unapplied credit counts.

Applied credit already posts as a payment, so balances and aging
reflect it; these views additionally subtract credit still sitting
unapplied. Spending the credit itself lives in
:mod:`frostline.billing_extras_apply`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import billing_extras, billing_reports
from frostline.money import format_money


def customer_position(conn: sqlite3.Connection, customer_code: str) -> dict[str, Any]:
    """Open balance, unapplied credit, and the net a customer owes.

    ``open_balance_cents`` already reflects credit that has been
    applied (it posts as a payment); ``net_owed_cents`` additionally
    subtracts credit still sitting unapplied, which is the number to
    quote when a customer asks what they actually have to pay.
    """
    balance = billing_reports.customer_balance(conn, customer_code)
    unapplied = billing_extras.unapplied_credit_cents(conn, customer_code)
    net = int(balance["open_balance_cents"]) - unapplied
    return {
        **balance,
        "unapplied_credit_cents": unapplied,
        "unapplied_credit_display": format_money(unapplied),
        "net_owed_cents": net,
        "net_owed_display": format_money(net),
    }


def aging_with_credit(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Aging report with unapplied credit shown against each customer.

    Applied credit already reduces the buckets (it is a payment);
    this adds the unapplied remainder and a net total per customer so
    collections does not chase a customer who is holding credit.
    """
    report = billing_reports.aging_report(conn, as_of=as_of)
    credit_rows = conn.execute(
        "SELECT customers.code AS customer_code, "
        "SUM(credit_notes.amount_cents - credit_notes.applied_cents "
        "- credit_notes.refunded_cents) AS unapplied "
        "FROM credit_notes JOIN customers ON customers.id = credit_notes.customer_id "
        "WHERE credit_notes.status != 'void' "
        "GROUP BY customers.code HAVING unapplied > 0"
    ).fetchall()
    credit_by_code = {str(row["customer_code"]): int(row["unapplied"]) for row in credit_rows}
    seen: set[str] = set()
    for entry in report["customers"]:
        code = str(entry["customer_code"])
        seen.add(code)
        unapplied = credit_by_code.get(code, 0)
        entry["unapplied_credit_cents"] = unapplied
        entry["net_total_cents"] = int(entry["total_cents"]) - unapplied
        entry["net_total_display"] = format_money(entry["net_total_cents"])
    for code, unapplied in sorted(credit_by_code.items()):
        if code in seen:
            continue
        report["customers"].append(
            {
                "customer_code": code,
                "current": 0,
                "days_1_30": 0,
                "days_31_60": 0,
                "days_61_90": 0,
                "days_90_plus": 0,
                "total_cents": 0,
                "total_display": format_money(0),
                "open_invoices": 0,
                "unapplied_credit_cents": unapplied,
                "net_total_cents": -unapplied,
                "net_total_display": format_money(-unapplied),
            }
        )
    total_unapplied = sum(credit_by_code.values())
    report["totals"]["unapplied_credit_cents"] = total_unapplied
    report["totals"]["net_total_cents"] = int(report["totals"]["total_cents"]) - total_unapplied
    report["totals"]["net_total_display"] = format_money(report["totals"]["net_total_cents"])
    return report
