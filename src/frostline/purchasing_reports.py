"""Three-way match and payables aging for purchasing.

The match compares, per purchase-order line, what was ordered, what
was received, and what supplier invoices have billed — quantity and
money — and names the variance instead of hiding it in a total.
Void invoices never count as billed. Payables aging buckets
outstanding invoice balances by how far past due they are.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import ValidationError
from frostline.money import format_cents
from frostline.purchasing import _po_lines, _po_row
from frostline.purchasing_invoices import _invoice_totals
from frostline.purchasing_schema import require_purchasing_schema
from frostline.timeutil import days_between, format_date, today_utc
from frostline.validation import (
    AGING_BUCKETS,
    aging_bucket,
    require_code,
    require_date,
    where_clause,
)


def _match_status(*, ordered: int, received: int, invoiced: int, price_variance_cents: int) -> str:
    if invoiced > received:
        return "invoiced_over_received"
    if received > ordered:
        return "over_received"
    if price_variance_cents != 0:
        return "price_variance"
    if received < ordered:
        return "short_received"
    if invoiced < received:
        return "awaiting_invoice"
    return "matched"


def three_way_match(
    conn: sqlite3.Connection,
    *,
    purchase_order_number: str | None = None,
    supplier_code: str | None = None,
    variances_only: bool = False,
) -> dict[str, Any]:
    """Ordered vs received vs invoiced, per purchase-order line.

    ``price_variance_cents`` is what invoicing charged beyond the
    ordered unit price for the invoiced quantity (negative when the
    supplier billed less). Lines invoiced without an order line
    (freight and the like) are reported as ``unmatched_charges``.
    """
    require_purchasing_schema(conn)
    if not isinstance(variances_only, bool):
        raise ValidationError(f"variances_only must be true or false, got {variances_only!r}")
    clauses: list[str] = []
    params: list[object] = []
    if purchase_order_number is not None:
        order = _po_row(conn, purchase_order_number)
        clauses.append("po.id = ?")
        params.append(int(order["id"]))
    if supplier_code is not None:
        clauses.append("s.code = ?")
        params.append(require_code(supplier_code, field="supplier code"))
    where = where_clause(clauses)
    orders = conn.execute(
        "SELECT po.*, s.code AS supplier_code FROM purchase_orders po "  # noqa: S608
        f"JOIN suppliers s ON s.id = po.supplier_id {where} ORDER BY po.number",
        params,
    ).fetchall()
    invoiced_by_line: dict[int, tuple[int, int]] = {}
    for row in conn.execute(
        "SELECT il.purchase_order_line_id AS line_id, SUM(il.qty) AS qty, "
        "SUM(il.qty * il.unit_cents) AS amount FROM supplier_invoice_lines il "
        "JOIN supplier_invoices i ON i.id = il.supplier_invoice_id "
        "WHERE i.voided_at = '' AND il.purchase_order_line_id IS NOT NULL "
        "GROUP BY il.purchase_order_line_id"
    ):
        invoiced_by_line[int(row["line_id"])] = (int(row["qty"]), int(row["amount"]))
    rows: list[dict[str, Any]] = []
    for order in orders:
        for line in _po_lines(conn, int(order["id"])):
            ordered = int(line["qty_ordered"])
            received = int(line["qty_received"])
            unit = int(line["unit_cents"])
            invoiced_qty, invoiced_amount = invoiced_by_line.get(int(line["id"]), (0, 0))
            price_variance = invoiced_amount - invoiced_qty * unit
            status = _match_status(
                ordered=ordered,
                received=received,
                invoiced=invoiced_qty,
                price_variance_cents=price_variance,
            )
            if variances_only and status == "matched":
                continue
            rows.append(
                {
                    "purchase_order_number": order["number"],
                    "supplier_code": order["supplier_code"],
                    "order_status": order["status"],
                    "line_no": int(line["line_no"]),
                    "item_code": line["item_code"],
                    "qty_ordered": ordered,
                    "qty_received": received,
                    "qty_rejected": int(line["qty_rejected"]),
                    "qty_invoiced": invoiced_qty,
                    "unit_cents": unit,
                    "ordered_cents": ordered * unit,
                    "received_cents": received * unit,
                    "invoiced_cents": invoiced_amount,
                    "price_variance_cents": price_variance,
                    "status": status,
                }
            )
    # Unmatched charges belong to an invoice on a purchase order, so
    # they follow the same order/supplier filter as the lines above.
    unmatched_clauses = ["i.voided_at = ''", "il.purchase_order_line_id IS NULL", *clauses]
    unmatched = conn.execute(
        "SELECT COALESCE(SUM(il.qty * il.unit_cents), 0) AS amount, COUNT(*) AS n "  # noqa: S608
        "FROM supplier_invoice_lines il "
        "JOIN supplier_invoices i ON i.id = il.supplier_invoice_id "
        "JOIN purchase_orders po ON po.id = i.purchase_order_id "
        "JOIN suppliers s ON s.id = po.supplier_id "
        f"WHERE {' AND '.join(unmatched_clauses)}",
        params,
    ).fetchone()
    return {
        "lines": rows,
        "line_count": len(rows),
        "variance_count": sum(1 for row in rows if row["status"] != "matched"),
        "ordered_cents": sum(row["ordered_cents"] for row in rows),
        "received_cents": sum(row["received_cents"] for row in rows),
        "invoiced_cents": sum(row["invoiced_cents"] for row in rows),
        "price_variance_cents": sum(row["price_variance_cents"] for row in rows),
        "unmatched_charges_cents": int(unmatched["amount"]),
        "unmatched_charge_lines": int(unmatched["n"]),
    }


def payables_aging(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, Any]:
    """Outstanding supplier balances bucketed by days past due."""
    require_purchasing_schema(conn)
    if as_of is not None and not isinstance(as_of, str):
        raise ValidationError(f"as_of must be a date, got {as_of!r}")
    moment = require_date(as_of, field="as_of") if as_of is not None else today_utc()
    invoices = conn.execute(
        "SELECT i.*, s.code AS supplier_code, s.name AS supplier_name "
        "FROM supplier_invoices i JOIN suppliers s ON s.id = i.supplier_id "
        "WHERE i.voided_at = '' ORDER BY s.code, i.due_at"
    ).fetchall()
    by_supplier: dict[str, dict[str, Any]] = {}
    totals = dict.fromkeys(AGING_BUCKETS, 0)
    open_count = 0
    for invoice in invoices:
        total, paid = _invoice_totals(conn, int(invoice["id"]))
        outstanding = total - paid
        if outstanding <= 0:
            continue
        open_count += 1
        due = require_date(invoice["due_at"], field="due_at")
        bucket = aging_bucket(days_between(due, moment))
        entry = by_supplier.setdefault(
            invoice["supplier_code"],
            {
                "supplier_code": invoice["supplier_code"],
                "supplier_name": invoice["supplier_name"],
                **dict.fromkeys(AGING_BUCKETS, 0),
                "total_cents": 0,
                "open_invoices": 0,
            },
        )
        entry[bucket] += outstanding
        entry["total_cents"] += outstanding
        entry["open_invoices"] += 1
        totals[bucket] += outstanding
    suppliers = sorted(by_supplier.values(), key=lambda entry: entry["supplier_code"])
    for entry in suppliers:
        entry["total_display"] = format_cents(entry["total_cents"])
    total_outstanding = sum(totals.values())
    return {
        "as_of": format_date(moment),
        "suppliers": suppliers,
        **totals,
        "total_cents": total_outstanding,
        "total_display": format_cents(total_outstanding),
        "open_invoices": open_count,
    }
