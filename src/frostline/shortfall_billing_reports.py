"""Operator-facing shortfall billing reports.

The charge/claim/release machinery lives in
:mod:`frostline.shortfall_billing`; this module is its read-only
face: the per-customer bill preview, the billed-links listing, and
the unbilled aging report (including the unpriced section --
settled shortfall no rate can price yet, which no invoice picks
up until a tier or rate card prices storage). Split from the core
module at the 500-line cap; the public names are re-exported from
``shortfall_billing`` so callers keep one import.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

from frostline.billing_charge_links import Aging, BilledLinksKwargs, billed_charge_links
from frostline.billing_rates import get_customer
from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.shortfall_billing import _charge_line, _settled_charges
from frostline.shortfall_billing_schema import require_shortfall_billing_schema
from frostline.timeutil import format_date, parse_date, today_utc
from frostline.validation import require_date

if TYPE_CHECKING:
    from typing_extensions import Unpack


def preview_shortfall_billing(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    period_start: str,
    period_end: str,
) -> dict[str, Any]:
    """What the next invoice for this customer/period would charge.

    The operator-facing preview behind ``contracts bill-preview``:
    the same selection the billing preview makes, plus the settled
    months that price at zero and the ones no rate can price yet,
    so nothing settled is silently missing from the picture.
    """
    require_shortfall_billing_schema(conn)
    customer = get_customer(conn, customer_code)
    start = require_date(period_start, field="period start")
    end = require_date(period_end, field="period end")
    if end < start:
        raise ValidationError(f"period end {end} is before period start {start}")
    entries = _settled_charges(
        conn,
        customer_id=int(customer["id"]),
        period_start=start,
        period_end=end,
        through=today_utc(),
    )
    billable = [e for e in entries if e["fee_cents"] is not None and int(e["fee_cents"]) > 0]
    unpriced = [e for e in entries if e["fee_cents"] is None]
    total = sum(int(e["fee_cents"]) for e in billable)
    return {
        "customer_code": customer["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "contract_months": [_public_entry(e) for e in billable],
        "lines": [_charge_line(e) for e in billable],
        "contract_month_count": len(billable),
        "zero_fee_count": len(entries) - len(billable) - len(unpriced),
        "unpriced_count": len(unpriced),
        "unpriced": [_public_entry(e) for e in unpriced],
        "total_cents": total,
        "total_display": format_money(total),
    }


def billed_shortfall(
    conn: sqlite3.Connection, **kwargs: Unpack[BilledLinksKwargs]
) -> list[dict[str, Any]]:
    """Shortfall billing links, newest claim first, for inspection."""
    require_shortfall_billing_schema(conn)
    return billed_charge_links(
        conn,
        select_sql=(
            "SELECT contracts.number AS contract_number, links.month, "
            "customers.code AS customer_code, invoices.number AS invoice_number, "
            "invoices.status AS invoice_status, links.shortfall_unit_days, "
            "links.storage_rate_cents, links.fee_bps, links.charge_cents, "
            "links.billed_at, links.billed_by, links.released_at, links.release_reason"
        ),
        from_sql=(
            "FROM contract_shortfall_billing links "
            "JOIN customer_contracts contracts ON contracts.id = links.contract_id "
            "JOIN invoices ON invoices.id = links.invoice_id "
            "JOIN customers ON customers.id = invoices.customer_id"
        ),
        customer_clause="invoices.customer_id = ?",
        **kwargs,
    )


def unbilled_shortfall(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Settled, positively priced, unbilled shortfall with aging.

    Age is whole days from the covered window end to ``as_of``
    (today UTC by default). Months whose fee no rate can price are
    their own section, since giving them a rate is the operator
    action this report exists to prompt.
    """
    require_shortfall_billing_schema(conn)
    as_of_day = require_date(as_of, field="as of") if as_of is not None else today_utc()
    customer_id = (
        int(get_customer(conn, customer_code)["id"]) if customer_code is not None else None
    )
    entries = _settled_charges(
        conn, customer_id=customer_id, period_start=None, period_end=None, through=as_of_day
    )
    aging = Aging()
    contract_months: list[dict[str, Any]] = []
    unpriced: list[dict[str, Any]] = []
    total = 0
    for entry in entries:
        window_end = parse_date(str(entry["window_end"]), field="window end")
        age = max(0, (as_of_day - window_end).days)
        if entry["fee_cents"] is None:
            unpriced.append(_aging_entry(entry, age))
            continue
        charge = int(entry["fee_cents"])
        if charge <= 0:
            continue
        aging.add(age, charge)
        total += charge
        contract_months.append(_aging_entry(entry, age))
    return {
        "as_of": format_date(as_of_day),
        "customer_code": customer_code.upper() if customer_code else None,
        "contract_month_count": len(contract_months),
        "total_cents": total,
        "total_display": format_money(total),
        "buckets": aging.buckets,
        "bucket_cents": aging.bucket_cents,
        "contract_months": contract_months,
        "unpriced_count": len(unpriced),
        "unpriced": unpriced,
    }


def _public_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_number": entry["contract_number"],
        "customer_code": entry["customer_code"],
        "month": entry["month"],
        "window_start": entry["window_start"],
        "window_end": entry["window_end"],
        "committed_unit_days": entry["committed_unit_days"],
        "actual_unit_days": entry["actual_unit_days"],
        "shortfall_unit_days": entry["shortfall_unit_days"],
        "storage_rate_cents": entry["storage_rate_cents"],
        "fee_bps": entry["fee_bps"],
        "fee_cents": entry["fee_cents"],
        "fee_display": (
            format_money(int(entry["fee_cents"])) if entry["fee_cents"] is not None else None
        ),
    }


def _aging_entry(entry: dict[str, Any], age_days: int) -> dict[str, Any]:
    public = _public_entry(entry)
    public["age_days"] = age_days
    return public
