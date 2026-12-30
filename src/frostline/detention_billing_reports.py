"""Operator-facing detention billing reports.

The charge/claim/release machinery lives in
:mod:`frostline.detention_billing`; this module is its read-only
face: the per-customer bill preview, the billed-links listing, and
the unbilled aging report (including the unassigned section --
settled detention with no payer yet, which no invoice picks up
until an operator assigns it). Split from the core module at the
500-line cap; the public names are re-exported from
``detention_billing`` so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.billing_charge_links import Aging, BilledLinksKwargs, billed_charge_links
from frostline.billing_rates import get_customer
from frostline.detention_billing_schema import require_detention_billing_schema
from frostline.detention_billing_settled import _settled_rows, detention_charge_lines
from frostline.money import format_money
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import require_date, require_period

if TYPE_CHECKING:
    from typing_extensions import Unpack


def preview_detention_billing(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
) -> dict[str, Any]:
    """What the next invoice for this customer/period would charge.

    The operator-facing preview behind ``dock bill-preview``: the
    same selection the billing preview makes, plus the period's
    unassigned detention, which no invoice will pick up until an
    operator assigns it a payer.
    """
    require_detention_billing_schema(conn)
    customer = get_customer(conn, customer_code)
    start, end = require_period(period_start, period_end)
    lines, appointments = detention_charge_lines(
        conn, customer_id=int(customer["id"]), period_start=start, period_end=end
    )
    unassigned = _settled_rows(
        conn, customer_id=None, period_start=start, period_end=end, unassigned_only=True
    )
    total = sum(int(line["amount_cents"]) for line in lines)
    return {
        "customer_code": customer["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "appointments": appointments,
        "lines": lines,
        "appointment_count": len(appointments),
        "unassigned_count": len(unassigned),
        "unassigned_cents": sum(int(e["charge_cents"]) for e in unassigned),
        "total_cents": total,
        "total_display": format_money(total),
    }


def billed_detention(
    conn: sqlite3.Connection, **kwargs: Unpack[BilledLinksKwargs]
) -> list[dict[str, Any]]:
    """Detention billing links, newest claim first, for inspection.

    The customer filter matches the invoice's customer -- who was
    actually charged -- not today's payer resolution, which an
    assignment may have moved since.
    """
    require_detention_billing_schema(conn)
    return billed_charge_links(
        conn,
        select_sql=(
            "SELECT appts.number AS appointment_number, appts.departed_at, "
            "carriers.code AS carrier_code, customers.code AS customer_code, "
            "invoices.number AS invoice_number, invoices.status AS invoice_status, "
            "links.detention_minutes, links.charge_cents, links.billed_at, "
            "links.billed_by, links.released_at, links.release_reason"
        ),
        from_sql=(
            "FROM dock_detention_billing links "
            "JOIN dock_appointments appts ON appts.id = links.appointment_id "
            "JOIN dock_carriers carriers ON carriers.id = appts.carrier_id "
            "JOIN invoices ON invoices.id = links.invoice_id "
            "JOIN customers ON customers.id = invoices.customer_id"
        ),
        customer_clause="invoices.customer_id = ?",
        **kwargs,
    )


def unbilled_detention(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Settled, charged, unbilled detention with an aging profile.

    Age is whole days from the departure date to ``as_of`` (today
    UTC by default), floored at zero. Without a customer filter the
    report also carries the unassigned charges -- settled money
    with no payer yet -- as their own section, since assigning
    them is the operator action this report exists to prompt.
    """
    require_detention_billing_schema(conn)
    as_of_day = require_date(as_of, field="as of") if as_of is not None else today_utc()
    customer_id = (
        int(get_customer(conn, customer_code)["id"]) if customer_code is not None else None
    )
    entries = _settled_rows(conn, customer_id=customer_id, period_start=None, period_end=None)
    if customer_id is None:
        entries = [e for e in entries if e["payer_id"] is not None]
    aging = Aging()
    appointments: list[dict[str, Any]] = []
    total = 0
    for entry in entries:
        departed_day = parse_date(str(entry["departed_at"])[:10], field="departed at")
        age = max(0, (as_of_day - departed_day).days)
        charge = int(entry["charge_cents"])
        aging.add(age, charge)
        total += charge
        appointments.append(_aging_entry(entry, age))
    unassigned: list[dict[str, Any]] = []
    if customer_id is None:
        for entry in _settled_rows(
            conn, customer_id=None, period_start=None, period_end=None, unassigned_only=True
        ):
            departed_day = parse_date(str(entry["departed_at"])[:10], field="departed at")
            unassigned.append(_aging_entry(entry, max(0, (as_of_day - departed_day).days)))
    return {
        "as_of": format_date(as_of_day),
        "customer_code": customer_code.upper() if customer_code else None,
        "appointment_count": len(appointments),
        "total_cents": total,
        "total_display": format_money(total),
        "buckets": aging.buckets,
        "bucket_cents": aging.bucket_cents,
        "appointments": appointments,
        "unassigned_count": len(unassigned),
        "unassigned_cents": sum(int(e["charge_cents"]) for e in unassigned),
        "unassigned": unassigned,
    }


def _aging_entry(entry: dict[str, Any], age_days: int) -> dict[str, Any]:
    return {
        "number": str(entry["number"]),
        "carrier_code": str(entry["carrier_code"]),
        "customer_code": entry["payer_code"],
        "payer_source": str(entry["payer_source"]),
        "reference_kind": str(entry["reference_kind"]),
        "reference_code": str(entry["reference_code"]),
        "departed_at": str(entry["departed_at"]),
        "age_days": age_days,
        "detention_minutes": int(entry["detention_minutes"]),
        "charge_cents": int(entry["charge_cents"]),
        "charge_display": format_money(int(entry["charge_cents"])),
    }
