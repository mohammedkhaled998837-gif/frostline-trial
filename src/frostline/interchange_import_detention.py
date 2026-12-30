"""Detention billing handlers for snapshot import (format version 7).

Assignments are keyed by appointment number, billing links by
appointment and invoice number. Invoices are not snapshot entities,
so a link imports only when its invoice already exists for the
appointment's resolved payer -- explicit assignment first, then the
customer behind the receipt or order reference, mirroring
``detention_billing`` -- and carries the matching ``detention``
line at the exact charge. Minutes and charge are re-derived from
the appointment's window, departure, and booked rate, so a link
that disagrees with its appointment is refused. A link is history:
an identical re-import converges, an active link may gain its
release, and a second active link is refused typed instead of
hitting the partial unique index. Reassigning the payer while a
live invoice holds the charge is refused, as the service refuses
it; restoring into a fresh database still works because links
land after assignments.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.dock_reports import detention
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_billing import (
    _BILLING_LINK_TAIL,
    _billed_tail,
    _import_billing_link,
    _link_invoice,
    _require_charge_line,
)
from frostline.interchange_import_common import (
    _existing_row,
    _int,
    _resolve_code,
    _text,
)
from frostline.timeutil import normalize_ts
from frostline.validation import (
    actor_name,
    optional_text,
    require_code,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _payer_id(imp: _Importer, appointment: Any) -> int | None:
    """Assignment first, then reference customer, else unassigned."""
    row = imp.conn.execute(
        "SELECT COALESCE(assign.customer_id, receipts.customer_id, "
        "orders.customer_id) AS payer_id "
        "FROM dock_appointments appts "
        "LEFT JOIN dock_detention_assignments assign "
        "ON assign.appointment_id = appts.id "
        "LEFT JOIN receipts ON appts.reference_kind = 'receipt' "
        "AND receipts.reference = appts.reference_code "
        "LEFT JOIN orders ON appts.reference_kind = 'order' "
        "AND orders.reference = appts.reference_code "
        "WHERE appts.id = ?",
        (int(appointment["id"]),),
    ).fetchone()
    return int(row["payer_id"]) if row is not None and row["payer_id"] is not None else None


def _held_live_invoice(imp: _Importer, appointment_id: int) -> Any:
    return imp.conn.execute(
        "SELECT invoices.number AS invoice_number, invoices.customer_id "
        "FROM dock_detention_billing links "
        "JOIN invoices ON invoices.id = links.invoice_id "
        "WHERE links.appointment_id = ? AND links.released_at = '' "
        "AND invoices.status != 'void' LIMIT 1",
        (appointment_id,),
    ).fetchone()


def import_dock_detention_assignments(imp: _Importer, rows: list[Any]) -> None:
    fields = ("customer_id", "assigned_at", "assigned_by", "note")

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "appointment_number"), field="appointment_number")
        appointment = _existing_row(imp.conn, "dock_appointments", "number", number)
        if appointment is None:
            raise NotFoundError("dock appointment", number)
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer_id = _resolve_code(imp.conn, "customers", "customer", customer_code)
        values = (
            customer_id,
            normalize_ts(_text(row, "assigned_at"), field="assigned_at"),
            actor_name(_text(row, "assigned_by", default="operator")),
            optional_text(_text(row, "note"), field="note", max_length=200),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM dock_detention_assignments WHERE appointment_id = ?",
            (int(appointment["id"]),),
        ).fetchone()
        identical = existing_row is not None and values == tuple(
            existing_row[field] for field in fields
        )
        if not identical and (existing_row is None or imp.on_conflict == "update"):
            held = _held_live_invoice(imp, int(appointment["id"]))
            if held is not None and int(held["customer_id"]) != customer_id:
                raise StateError(
                    f"appointment {number} detention is already billed "
                    f"on invoice {held['invoice_number']}; void that "
                    "invoice before reassigning the payer"
                )
        # The assignment primary key is the appointment itself, so
        # the update cannot use the shared id-keyed upsert shape.
        imp.upsert(
            "dock_detention_assignments",
            number,
            int(appointment["id"]) if existing_row is not None else None,
            insert_sql=(
                "INSERT INTO dock_detention_assignments (appointment_id, "
                "customer_id, assigned_at, assigned_by, note) "
                "VALUES (?, ?, ?, ?, ?)"
            ),
            insert_params=(int(appointment["id"]), *values),
            update_sql=(
                "UPDATE dock_detention_assignments SET customer_id = ?, "
                "assigned_at = ?, assigned_by = ?, note = ? "
                "WHERE appointment_id = ?"
            ),
            update_params=(*values, int(appointment["id"])),
        )

    imp._each("dock_detention_assignments", rows, handle)


def import_dock_detention_billing(imp: _Importer, rows: list[Any]) -> None:
    fields = ("detention_minutes", *_BILLING_LINK_TAIL)

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "appointment_number"), field="appointment_number")
        appointment = _existing_row(imp.conn, "dock_appointments", "number", number)
        if appointment is None:
            raise NotFoundError("dock appointment", number)
        payer_id = _payer_id(imp, appointment)
        if payer_id is None:
            raise ValidationError(
                f"appointment {number} detention has no payer; assign "
                "a customer before importing its billing link"
            )
        invoice, invoice_number = _link_invoice(
            imp,
            row,
            customer_id=payer_id,
            owner_phrase=f"the payer of appointment {number} detention",
        )
        minutes = require_positive_int(_int(row, "detention_minutes"), field="detention minutes")
        charge = require_positive_int(_int(row, "charge_cents"), field="charge_cents")
        derived_minutes, derived_cents = detention(appointment)
        if (
            str(appointment["status"]) != "completed"
            or derived_minutes != minutes
            or derived_cents != charge
        ):
            raise ValidationError(
                f"appointment {number} is {appointment['status']} with "
                f"detention {derived_minutes} minutes / {derived_cents} "
                "cents; only a completed appointment bills, at its "
                "exact derived charge"
            )
        _require_charge_line(
            imp,
            invoice_id=int(invoice["id"]),
            invoice_number=invoice_number,
            kind="detention",
            charge=charge,
            owner_phrase=f"appointment {number}",
        )
        _import_billing_link(
            imp,
            table="dock_detention_billing",
            key=f"{number}/{invoice_number}",
            fields=fields,
            values=(minutes, charge, *_billed_tail(row)),
            insert_prefix=("appointment_id", "invoice_id"),
            prefix_values=(int(appointment["id"]), int(invoice["id"])),
            existing_where="appointment_id = ? AND invoice_id = ?",
            existing_params=(int(appointment["id"]), int(invoice["id"])),
            active_where="b.appointment_id = ?",
            active_params=(int(appointment["id"]), int(invoice["id"])),
            conflict_phrase=f"appointment {number} already holds an active detention billing link",
            history_label=(
                f"detention billing link for appointment {number} on invoice {invoice_number}"
            ),
        )

    imp._each("dock_detention_billing", rows, handle)
