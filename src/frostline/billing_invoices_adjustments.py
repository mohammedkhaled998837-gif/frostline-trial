"""Draft invoice adjustments: manual lines and total recomputation.

Split out of :mod:`frostline.billing_invoices` (which owns draft
generation and reads); ``add_adjustment`` is re-exported there so
callers see one invoice module. Only draft invoices can be adjusted:
once issued, a correction belongs on its own document.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit, db, tax
from frostline.billing_invoice_store import settlement_guidance_for_invoice
from frostline.errors import StateError, ValidationError
from frostline.money import format_money, tax_cents
from frostline.validation import require_text

_audit = audit.entity_recorder("invoice", "invoice")


def _outside_floor_cents(conn: sqlite3.Connection, number: str) -> int:
    """Signed total of the lines that stand outside the minimum charge.

    A discount comes off the floored total and a settlement belongs
    to another month, so the floor derivation must not count either
    among the service lines it tops up; the total is kept beside the
    stored floor, keyed by invoice number.
    """
    raw = db.get_setting(conn, f"invoice:{number}:discount_cents")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _floor_cents(conn: sqlite3.Connection, row: sqlite3.Row) -> int | None:
    """The invoice's stored minimum floor, inferred for legacy drafts."""
    raw = db.get_setting(conn, f"invoice:{row['number']}:min_charge_cents")
    if raw.isdigit():
        return int(raw)
    has_minimum = conn.execute(
        "SELECT 1 FROM invoice_lines WHERE invoice_id = ? AND kind = 'minimum'",
        (int(row["id"]),),
    ).fetchone()
    return int(row["subtotal_cents"]) if has_minimum else None


def _refloor_minimum(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Re-derive the minimum top-up at the invoice's own floor.

    The top-up is not a fixed charge: it is the gap between the
    other lines and the minimum charge stored when the invoice was
    generated. A correction that moves the other lines while they
    stay below that floor changes the gap, not the floored subtotal
    -- even when the other lines net negative, where dropping the
    top-up would take the draft below zero -- and a correction that
    lifts them past the floor removes the top-up. The floor never
    re-reads today's rate card. Invoices
    generated before the floor was stored infer it once from the
    subtotal their existing top-up produced, then keep it.
    """
    invoice_id = int(row["id"])
    minimum_lines = conn.execute(
        "SELECT id FROM invoice_lines WHERE invoice_id = ? AND kind = 'minimum' ORDER BY id",
        (invoice_id,),
    ).fetchall()
    raw = db.get_setting(conn, f"invoice:{row['number']}:min_charge_cents")
    if raw.isdigit():
        floor = int(raw)
    elif minimum_lines:
        floor = int(row["subtotal_cents"])
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"invoice:{row['number']}:min_charge_cents", str(floor)),
        )
    else:
        return
    excl_row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS subtotal FROM invoice_lines "
        "WHERE invoice_id = ? AND kind != 'minimum'",
        (invoice_id,),
    ).fetchone()
    # Discount and settlement lines stand outside the floor: exclude
    # them from the service total the top-up is derived from, or the
    # top-up would move by their amount and swallow it.
    excl = int(excl_row["subtotal"]) - _outside_floor_cents(conn, str(row["number"]))
    top_up = floor - excl if floor > 0 and excl < floor else 0
    keep_id = -1
    if top_up and minimum_lines:
        keep_id = int(minimum_lines[0]["id"])
        conn.execute("UPDATE invoice_lines SET amount_cents = ? WHERE id = ?", (top_up, keep_id))
    elif top_up:
        cursor = conn.execute(
            "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
            "unit_cents, amount_cents) VALUES (?, 'minimum', ?, 0, 0, ?)",
            (
                invoice_id,
                f"Minimum charge top-up {row['period_start']} to {row['period_end']}",
                top_up,
            ),
        )
        keep_id = int(cursor.lastrowid or 0)
    conn.execute(
        "DELETE FROM invoice_lines WHERE invoice_id = ? AND kind = 'minimum' AND id != ?",
        (invoice_id, keep_id),
    )


def _recompute_totals(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Refresh subtotal/tax/total from lines; call inside a transaction."""
    _refloor_minimum(conn, row)
    total_row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS subtotal FROM invoice_lines WHERE invoice_id = ?",
        (int(row["id"]),),
    ).fetchone()
    subtotal = int(total_row["subtotal"])
    # An invoice priced under a tax profile reprices per kind at its
    # snapshotted rates; otherwise the stored rate-card rate applies.
    # An invoice created outside generate_invoice has neither; keep
    # its tax as-is rather than inventing one.
    profile_tax = tax.recompute_invoice_tax(conn, int(row["id"]))
    if profile_tax is not None:
        tax_amount = profile_tax
    else:
        bps = _stored_tax_bps(conn, str(row["number"]))
        tax_amount = int(row["tax_cents"]) if bps is None else tax_cents(subtotal, bps)
    conn.execute(
        "UPDATE invoices SET subtotal_cents = ?, tax_cents = ?, total_cents = ? WHERE id = ?",
        (subtotal, tax_amount, subtotal + tax_amount, int(row["id"])),
    )


def add_adjustment(
    conn: sqlite3.Connection,
    number: str,
    *,
    amount_cents: int,
    description: str,
    actor: str | None = None,
    choice: str | None = None,
) -> dict[str, Any]:
    """Add a manual adjustment line to a draft invoice.

    Positive amounts charge more (a forklift fee, a damage claim);
    negative amounts credit the customer. The subtotal may reach zero
    but never below it: a net credit belongs on its own document.

    On a draft held at its minimum charge floor, a negative amount
    means one of two different things and the caller must say which
    with ``choice``: ``correction`` fixes a service charge, so the
    floor still applies and the total stays at the floored amount;
    ``discount`` takes money off the floored total itself.
    ``settlement`` corrects an invoice of another month, in either
    direction: it stands outside this month's floor, so the service
    lines and the top-up stay as they are.
    """
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents == 0:
        raise ValidationError(
            f"adjustment amount must be a non-zero number of cents, got {amount_cents!r}"
        )
    if choice not in (None, "correction", "discount", "settlement"):
        raise ValidationError(
            f"adjustment choice must be correction, discount or settlement, got {choice!r}"
        )
    if choice == "discount" and amount_cents > 0:
        raise ValidationError(
            "a discount must be a negative amount; use choice correction to charge more, "
            "or settlement if the amount belongs to another month"
        )
    text = require_text(description, field="adjustment description")
    with db.transaction(conn):
        row = _invoice_row(conn, number)
        if row["status"] != "draft":
            raise StateError(
                f"invoice {row['number']} is {row['status']}; only draft invoices "
                f"can be adjusted; "
                f"{settlement_guidance_for_invoice(conn, row, amount_cents=amount_cents)}"
            )
        if int(row["subtotal_cents"]) + amount_cents < 0:
            raise ValidationError(
                f"adjustment of {format_money(amount_cents)} would take invoice "
                f"{row['number']} below zero (subtotal {format_money(int(row['subtotal_cents']))})"
            )
        floor = _floor_cents(conn, row)
        if amount_cents < 0 and choice is None and floor:
            excl_row = conn.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) AS subtotal FROM invoice_lines "
                "WHERE invoice_id = ? AND kind != 'minimum'",
                (int(row["id"]),),
            ).fetchone()
            service = int(excl_row["subtotal"]) - _outside_floor_cents(conn, str(row["number"]))
            if service + amount_cents < floor:
                raise ValidationError(
                    f"invoice {row['number']} is held at its minimum charge floor of "
                    f"{format_money(floor)}; choose --choice correction if this fixes a "
                    "service charge (the floor still applies and the total stays at the "
                    "floored amount), --choice discount to take the amount off the "
                    "floored total, or --choice settlement if it corrects an invoice of "
                    "another month"
                )
        conn.execute(
            "INSERT INTO invoice_lines (invoice_id, kind, description, qty_units, "
            "unit_cents, amount_cents) VALUES (?, 'adjustment', ?, 0, 0, ?)",
            (int(row["id"]), text, amount_cents),
        )
        if choice in ("discount", "settlement"):
            outside = _outside_floor_cents(conn, str(row["number"])) + amount_cents
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"invoice:{row['number']}:discount_cents", str(outside)),
            )
        _recompute_totals(conn, row)
        _audit(
            conn,
            actor,
            "adjust",
            str(row["number"]),
            {"amount_cents": amount_cents, "description": text, "choice": choice},
        )
    invoice = get_invoice(conn, str(row["number"]))
    if (
        choice == "correction"
        and floor
        and any(line["kind"] == "minimum" for line in invoice["lines"])
    ):
        invoice["adjustment_note"] = (
            f"Correction applied: the minimum charge floor of {format_money(floor)} "
            f"still applies, so the total stays {format_money(int(invoice['total_cents']))}. "
            "To take money off the floored total instead, use --choice discount."
        )
    elif choice == "discount" and floor:
        invoice["adjustment_note"] = (
            f"Discount applied below the minimum charge floor of {format_money(floor)}: "
            f"the total is now {format_money(int(invoice['total_cents']))}."
        )
    elif choice == "settlement" and floor:
        invoice["adjustment_note"] = (
            f"Settlement applied outside the minimum charge floor of {format_money(floor)}: "
            f"the total is now {format_money(int(invoice['total_cents']))}."
        )
    return invoice


# Helpers from billing_invoices, imported last: that module
# re-exports add_adjustment from here, so importing them at the top
# would make this module fail to load when imported first. The
# functions above only call them at runtime.
from frostline.billing_invoices import (  # noqa: E402
    _invoice_row,
    _stored_tax_bps,
    get_invoice,
)
