"""Statement-pack document assembly.

Split from :mod:`frostline.portal` at the document seam: this module
builds the pack document (statement, invoices, credit notes,
payments, storage and SLA summaries) as a pure read, and
:mod:`frostline.portal` renders it to files, registers it, and
verifies bundles. Nothing here writes.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import billing, billing_extras_statements
from frostline.billing_void_dates import CREDIT_NOTE_VOIDED_AT_SQL, INVOICE_VOIDED_AT_SQL
from frostline.catalog import require_customer
from frostline.render import rows_to_dicts
from frostline.sla_reports import evaluate_customer
from frostline.timeutil import format_date, month_bounds
from frostline.validation import require_period

Connection = sqlite3.Connection
Record = dict[str, Any]

PACK_KIND = "statement_pack"


def month_window(month: str) -> tuple[str, str]:
    """Parse ``YYYY-MM`` into its first and last calendar days (ISO)."""
    first, last = month_bounds(month)
    return format_date(first), format_date(last)


def _invoices_issued(conn: Connection, customer_id: int, start: date, end: date) -> list[Record]:
    invoices = rows_to_dicts(
        list(
            conn.execute(
                "SELECT id, number, status, period_start, period_end, issued_at, due_at, "  # noqa: S608 - fixed void-date expression
                f"COALESCE(({INVOICE_VOIDED_AT_SQL}), '') AS voided_at, "
                "subtotal_cents, tax_cents, total_cents, paid_cents, "
                "total_cents - paid_cents AS balance_cents FROM invoices "
                "WHERE customer_id = ? "
                "AND (status IN ('issued', 'overdue', 'paid') "
                f"OR (status = 'void' AND ({INVOICE_VOIDED_AT_SQL}) IS NOT NULL "
                "AND issued_at != '')) "
                "AND substr(issued_at, 1, 10) BETWEEN ? AND ? ORDER BY issued_at, number",
                (customer_id, format_date(start), format_date(end)),
            )
        )
    )
    for invoice in invoices:
        invoice["lines"] = rows_to_dicts(
            list(
                conn.execute(
                    "SELECT kind, description, qty_units, unit_cents, amount_cents "
                    "FROM invoice_lines WHERE invoice_id = ? ORDER BY id",
                    (invoice["id"],),
                )
            )
        )
        del invoice["id"]
    return invoices


def _open_invoices(conn: Connection, customer_id: int, end: date) -> list[Record]:
    """Invoices with a balance at period end, paid-as-of that date."""
    rows = rows_to_dicts(
        list(
            conn.execute(
                "SELECT invoices.number, invoices.status, invoices.issued_at, "  # noqa: S608 - fixed void-date expression
                "invoices.due_at, invoices.total_cents, "
                "COALESCE((SELECT SUM(payments.amount_cents) FROM payments "
                " WHERE payments.invoice_id = invoices.id "
                " AND substr(payments.received_at, 1, 10) <= ?), 0) AS paid_as_of_cents "
                "FROM invoices WHERE invoices.customer_id = ? "
                "AND (invoices.status IN ('issued', 'overdue', 'paid') "
                "OR (invoices.status = 'void' "
                f"AND substr(({INVOICE_VOIDED_AT_SQL}), 1, 10) > ?)) "
                "AND substr(invoices.issued_at, 1, 10) <= ? "
                "ORDER BY invoices.due_at, invoices.number",
                (format_date(end), customer_id, format_date(end), format_date(end)),
            )
        )
    )
    open_rows: list[Record] = []
    for row in rows:
        balance = int(row["total_cents"]) - int(row["paid_as_of_cents"])
        if balance <= 0:
            continue
        row["balance_as_of_cents"] = balance
        row["overdue_as_of"] = bool(row["due_at"]) and str(row["due_at"])[:10] < format_date(end)
        open_rows.append(row)
    return open_rows


def _credit_notes(conn: Connection, customer_id: int, start: date, end: date) -> list[Record]:
    rows = rows_to_dicts(
        list(
            conn.execute(
                "SELECT credit_notes.number, invoices.number AS invoice_number, "  # noqa: S608 - fixed void-date expression
                "credit_notes.status, credit_notes.amount_cents, "
                "credit_notes.applied_cents, credit_notes.refunded_cents, "
                "credit_notes.reason, credit_notes.issued_at, "
                f"COALESCE(({CREDIT_NOTE_VOIDED_AT_SQL}), '') AS voided_at "
                "FROM credit_notes JOIN invoices ON invoices.id = credit_notes.invoice_id "
                "WHERE credit_notes.customer_id = ? "
                "AND (credit_notes.status != 'void' "
                f"OR ({CREDIT_NOTE_VOIDED_AT_SQL}) IS NOT NULL) "
                "AND substr(credit_notes.issued_at, 1, 10) BETWEEN ? AND ? "
                "ORDER BY credit_notes.issued_at, credit_notes.number",
                (customer_id, format_date(start), format_date(end)),
            )
        )
    )
    for row in rows:
        row["unapplied_cents"] = (
            int(row["amount_cents"]) - int(row["applied_cents"]) - int(row["refunded_cents"])
        )
    return rows


def _payments(conn: Connection, customer_id: int, start: date, end: date) -> list[Record]:
    return rows_to_dicts(
        list(
            conn.execute(
                "SELECT substr(payments.received_at, 1, 10) AS date, "
                "invoices.number AS invoice_number, payments.method, "
                "payments.reference, payments.amount_cents, payments.received_at "
                "FROM payments JOIN invoices ON invoices.id = payments.invoice_id "
                "WHERE invoices.customer_id = ? "
                "AND substr(payments.received_at, 1, 10) BETWEEN ? AND ? "
                "ORDER BY payments.received_at, payments.id",
                (customer_id, format_date(start), format_date(end)),
            )
        )
    )


def _storage_summary(conn: Connection, customer_code: str, start: date, end: date) -> Record:
    accrual = billing.storage_accrual(
        conn,
        customer_code=customer_code,
        period_start=format_date(start),
        period_end=format_date(end),
    )
    handling = billing.handling_quantities(
        conn,
        customer_code=customer_code,
        period_start=format_date(start),
        period_end=format_date(end),
    )
    lots: list[Record] = accrual["lots"]
    return {
        "days": accrual["days"],
        "unit_days": accrual["unit_days"],
        "opening_units": sum(int(lot["opening_units"]) for lot in lots),
        "closing_units": sum(int(lot["closing_units"]) for lot in lots),
        "lot_count": len(lots),
        "receiving_units": handling["receiving_units"],
        "picking_units": handling["picking_units"],
        "shipped_orders": handling["shipped_orders"],
        "lots": lots,
    }


def _sla_summary(conn: Connection, customer_code: str, start: date, end: date) -> Record:
    """SLA headline for the period, or an honest unavailable marker.

    A database that predates the SLA tables still gets its statement
    pack; the summary says so instead of failing the whole bundle or
    inventing targets.
    """
    present = conn.execute(
        "SELECT COUNT(*) AS n FROM sqlite_master "
        "WHERE type = 'table' AND name = 'customer_service_levels'"
    ).fetchone()
    if present is None or int(present["n"]) == 0:
        return {"available": False, "configured": False}
    evaluation = evaluate_customer(
        conn, customer_code, start=format_date(start), end=format_date(end)
    )
    level = evaluation["service_level"]
    orders = evaluation["orders"]
    exposure = evaluation["excursion_exposure"]
    return {
        "available": True,
        "configured": level["configured"],
        "dispatch_lead_hours": level["dispatch_lead_hours"],
        "otif_bp": orders["otif_bp"],
        "otif_target_bp": level["otif_target_bp"],
        "fill_rate_bp": orders["fill_rate_bp"],
        "dispatched_orders": orders["dispatched_orders"],
        "excursion_exposure_minutes": exposure["exposure_minutes"],
        "excursion_tolerance_minutes": level["excursion_tolerance_minutes"],
        "breach_count": evaluation["breach_count"],
        "met": evaluation["met"],
        "breaches": evaluation["breaches"],
    }


def build_statement_pack(
    conn: Connection, customer_code: str, *, period_start: str, period_end: str
) -> Record:
    """Assemble the pack document for one customer and period.

    Pure read: no registry row, no files. The document is exactly
    what ``statement.json`` carries on export.
    """
    customer = require_customer(conn, customer_code)
    start, end = require_period(period_start, period_end)
    code = str(customer["code"])
    statement = billing_extras_statements.customer_statement(
        conn, code, period_start=format_date(start), period_end=format_date(end)
    )
    return {
        "kind": PACK_KIND,
        "customer": {
            "code": code,
            "name": str(customer["name"]),
            "email": str(customer["email"]),
            "status": str(customer["status"]),
        },
        "period_start": format_date(start),
        "period_end": format_date(end),
        "statement": statement,
        "invoices": _invoices_issued(conn, int(customer["id"]), start, end),
        "open_invoices": _open_invoices(conn, int(customer["id"]), end),
        "credit_notes": _credit_notes(conn, int(customer["id"]), start, end),
        "payments": _payments(conn, int(customer["id"]), start, end),
        "storage": _storage_summary(conn, code, start, end),
        "sla": _sla_summary(conn, code, start, end),
    }
