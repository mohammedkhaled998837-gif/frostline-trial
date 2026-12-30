"""Customer-facing portal reports.

Two reads over the statement-pack document and registry:

- :func:`customer_summary` is the headline a customer sees first
  for a period: what was invoiced, paid, and credited, what is
  still owed (and how much of it is overdue at period end), how
  much storage and handling the period used, whether the SLA was
  met, and which registered pack carries the detail.
- :func:`pack_coverage` is the operator's month-end checklist:
  every non-closed customer, whether a pack exists for the period,
  and the latest pack when one does, so a missing statement is
  visible before the customer asks.

Balances come from the statement inside the pack document, never
recomputed here, so the summary and the bundle cannot disagree.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.money import format_money
from frostline.portal import list_statement_packs
from frostline.portal_document import build_statement_pack
from frostline.portal_schema import portal_present, require_portal_schema
from frostline.timeutil import format_date
from frostline.validation import require_period

Connection = sqlite3.Connection
Record = dict[str, Any]


def customer_summary(
    conn: Connection, customer_code: str, *, period_start: str, period_end: str
) -> Record:
    """Headline summary for one customer and period.

    A pure read like the pack document itself; the latest-pack
    fields are ``None`` when the registry table is absent or no
    pack has been generated for the period yet.
    """
    document = build_statement_pack(
        conn, customer_code, period_start=period_start, period_end=period_end
    )
    statement = document["statement"]
    open_invoices: list[Record] = document["open_invoices"]
    overdue = [invoice for invoice in open_invoices if invoice["overdue_as_of"]]
    credited = -sum(
        int(entry["amount_cents"])
        for entry in statement["entries"]
        if entry["kind"] == "credit_note"
    )
    latest_pack: Record | None = None
    if portal_present(conn):
        packs = [
            pack
            for pack in list_statement_packs(
                conn, customer_code=str(document["customer"]["code"]), limit=1000
            )
            if pack["period_start"] == document["period_start"]
            and pack["period_end"] == document["period_end"]
        ]
        if packs:
            latest = packs[0]
            latest_pack = {
                "number": latest["number"],
                "content_sha256": latest["content_sha256"],
                "directory": latest["directory"],
                "generated_by": latest["generated_by"],
                "created_at": latest["created_at"],
                "pack_count": len(packs),
            }
    storage = document["storage"]
    sla = document["sla"]
    return {
        "customer_code": document["customer"]["code"],
        "customer_name": document["customer"]["name"],
        "period_start": document["period_start"],
        "period_end": document["period_end"],
        "opening_balance_cents": statement["opening_balance_cents"],
        "invoiced_cents": statement["invoiced_cents"],
        "paid_cents": statement["paid_cents"],
        "credited_cents": credited,
        "closing_balance_cents": statement["closing_balance_cents"],
        "unapplied_credit_cents": statement["unapplied_credit_cents"],
        "net_owed_cents": statement["net_owed_cents"],
        "net_owed_display": format_money(int(statement["net_owed_cents"])),
        "invoice_count": len(document["invoices"]),
        "open_invoice_count": len(open_invoices),
        "open_balance_cents": sum(int(invoice["balance_as_of_cents"]) for invoice in open_invoices),
        "overdue_invoice_count": len(overdue),
        "overdue_balance_cents": sum(int(invoice["balance_as_of_cents"]) for invoice in overdue),
        "storage_unit_days": storage["unit_days"],
        "closing_units": storage["closing_units"],
        "receiving_units": storage["receiving_units"],
        "picking_units": storage["picking_units"],
        "shipped_orders": storage["shipped_orders"],
        "sla_available": sla["available"],
        "sla_configured": sla["configured"],
        "sla_met": sla.get("met"),
        "sla_otif_bp": sla.get("otif_bp"),
        "sla_breach_count": sla.get("breach_count"),
        "latest_pack": latest_pack,
    }


def pack_coverage(conn: Connection, *, period_start: str, period_end: str) -> Record:
    """Which customers have a statement pack for the period.

    Closed customers are excluded: they get no new statements.
    ``latest_pack_number`` is the most recently registered pack for
    the exact period; ``pack_count`` above one means the pack was
    regenerated after its contents moved.
    """
    require_portal_schema(conn)
    start, end = require_period(period_start, period_end)
    rows: list[Record] = []
    for customer in conn.execute(
        "SELECT id, code, name, status FROM customers WHERE status != 'closed' ORDER BY code"
    ):
        packs = conn.execute(
            "SELECT number, content_sha256, closing_balance_cents, "
            "net_owed_cents, created_at FROM portal_packs "
            "WHERE customer_id = ? AND period_start = ? AND period_end = ? "
            "ORDER BY id DESC",
            (int(customer["id"]), format_date(start), format_date(end)),
        ).fetchall()
        latest = packs[0] if packs else None
        rows.append(
            {
                "customer_code": str(customer["code"]),
                "customer_name": str(customer["name"]),
                "customer_status": str(customer["status"]),
                "has_pack": latest is not None,
                "pack_count": len(packs),
                "latest_pack_number": str(latest["number"]) if latest is not None else None,
                "content_sha256": (str(latest["content_sha256"]) if latest is not None else None),
                "closing_balance_cents": (
                    int(latest["closing_balance_cents"]) if latest is not None else None
                ),
                "net_owed_cents": (int(latest["net_owed_cents"]) if latest is not None else None),
                "generated_at": str(latest["created_at"]) if latest is not None else None,
            }
        )
    missing = [row["customer_code"] for row in rows if not row["has_pack"]]
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "customer_count": len(rows),
        "covered_count": len(rows) - len(missing),
        "missing_customer_codes": missing,
        "customers": rows,
    }
