"""Naming who pays one appointment's detention charge.

Split from :mod:`frostline.detention_billing` (which owns claiming
and releasing detention charges on invoices and re-exports
:func:`assign_detention_customer`) so each module stays reviewable.
An explicit assignment overrides reference derivation, and is
refused while a live invoice already holds the charge.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db
from frostline.billing_rates import get_customer
from frostline.detention_billing_schema import require_detention_billing_schema
from frostline.dock_reports import appointment_row, detention
from frostline.errors import StateError
from frostline.money import format_money
from frostline.timeutil import now_ts
from frostline.validation import actor_name, optional_text

_audit_appointment = audit.entity_recorder("dock_appointment", "dock")


def assign_detention_customer(
    conn: sqlite3.Connection,
    *,
    appointment_number: str,
    customer_code: str,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Name the customer who pays one appointment's detention.

    Overrides reference derivation from now on. Refused while a
    live invoice already holds the charge: that invoice priced the
    old payer, so void it (or release after voiding) before moving
    the charge to someone else.
    """
    require_detention_billing_schema(conn)
    cleaned_note = optional_text(note, field="note", max_length=200)
    with db.transaction(conn):
        appointment = appointment_row(conn, appointment_number)
        customer = get_customer(conn, customer_code)
        held = conn.execute(
            "SELECT invoices.number AS invoice_number "
            "FROM dock_detention_billing links "
            "JOIN invoices ON invoices.id = links.invoice_id "
            "WHERE links.appointment_id = ? AND links.released_at = '' "
            "AND invoices.status != 'void'",
            (int(appointment["id"]),),
        ).fetchone()
        if held is not None:
            raise StateError(
                f"appointment {appointment['number']} detention is already "
                f"billed on invoice {held['invoice_number']}; void that "
                "invoice before reassigning the payer"
            )
        previous = conn.execute(
            "SELECT customers.code AS code FROM dock_detention_assignments assign "
            "JOIN customers ON customers.id = assign.customer_id "
            "WHERE assign.appointment_id = ?",
            (int(appointment["id"]),),
        ).fetchone()
        conn.execute(
            "INSERT INTO dock_detention_assignments "
            "(appointment_id, customer_id, assigned_at, assigned_by, note) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(appointment_id) DO UPDATE SET "
            "customer_id = excluded.customer_id, "
            "assigned_at = excluded.assigned_at, "
            "assigned_by = excluded.assigned_by, note = excluded.note",
            (
                int(appointment["id"]),
                int(customer["id"]),
                now_ts(),
                actor_name(actor),
                cleaned_note,
            ),
        )
        minutes, cents = detention(appointment)
        _audit_appointment(
            conn,
            actor,
            "detention_assigned",
            str(appointment["number"]),
            {
                "customer_code": customer["code"],
                "previous_customer_code": previous["code"] if previous else "",
                "detention_minutes": minutes,
                "detention_cents": cents,
                "note": cleaned_note,
            },
        )
    return {
        "appointment_number": str(appointment["number"]),
        "customer_code": customer["code"],
        "previous_customer_code": previous["code"] if previous else "",
        "detention_minutes": minutes,
        "detention_cents": cents,
        "detention_display": format_money(cents),
    }
