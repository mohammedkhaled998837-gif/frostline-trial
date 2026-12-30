"""Contract reports: commitment shortfall and portfolio summary.

The shortfall report answers the monthly question a committed-volume
contract exists for: the customer promised ``committed_units_per_month``
units stored, so over a calendar month the commitment is that many
units times the days of the month the contract actually covers.
Actual volume is the same movement-ledger unit-days reconstruction
billing prices from, clipped to the contract window, so the report
and the invoice can never disagree about what was stored. The fee
is the shortfall unit-days priced at the applicable storage rate —
the tier the actual volume reached, else the rate card — times the
contract's shortfall fee basis points, rounded half-up to exact
cents. When neither a tier nor a rate card prices storage, the fee
is reported as ``None`` rather than invented.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import billing
from frostline.contracts import resolve_contract_rates
from frostline.contracts_common import _contract_row, _present
from frostline.contracts_schema import require_contracts_schema
from frostline.errors import StateError, ValidationError
from frostline.money import format_money
from frostline.timeutil import format_date, month_bounds, parse_date, today_utc
from frostline.validation import require_date


def _storage_rate_cents(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    customer_id: int,
    window_start: date,
    window_end: date,
    unit_days: int,
) -> int | None:
    """Storage rate the shortfall prices at: tier, else card, else None."""
    tier = resolve_contract_rates(
        conn,
        customer_id=customer_id,
        period_start=window_start,
        period_end=window_end,
        unit_days=unit_days,
    )
    if tier is not None and tier["rates"]["storage_cents_per_unit_day"] is not None:
        return int(tier["rates"]["storage_cents_per_unit_day"])
    try:
        card = billing.resolve_rate_card(
            conn, customer_code=customer_code, on_date=format_date(window_start)
        )
    except StateError:
        return None
    return int(card["storage_cents_per_unit_day"])


def shortfall_report(conn: sqlite3.Connection, number: str, *, month: str) -> dict[str, Any]:
    """Committed vs actual unit-days for one contract month.

    Only active and expired contracts report: a draft never bound
    anyone, and a terminated contract's commitment ended with it.
    The month must overlap the contract window; a partial overlap
    prorates the commitment to the covered days.
    """
    require_contracts_schema(conn)
    month_start, month_end = month_bounds(month)
    row = _contract_row(conn, number)
    if row["status"] not in ("active", "expired"):
        raise StateError(
            f"contract {row['number']} is {row['status']}; "
            "shortfall reports cover active and expired contracts"
        )
    valid_from = parse_date(str(row["valid_from"]), field="valid from")
    valid_to = parse_date(str(row["valid_to"]), field="valid to")
    window_start = max(month_start, valid_from)
    window_end = min(month_end, valid_to)
    if window_end < window_start:
        raise ValidationError(
            f"month {month} does not overlap contract {row['number']} "
            f"({row['valid_from']} to {row['valid_to']})"
        )
    presented = _present(conn, row)
    customer_code = str(presented["customer_code"])
    accrual = billing.storage_accrual(
        conn,
        customer_code=customer_code,
        period_start=format_date(window_start),
        period_end=format_date(window_end),
    )
    covered_days = (window_end - window_start).days + 1
    committed_units = int(row["committed_units_per_month"])
    committed_unit_days = committed_units * covered_days
    actual_unit_days = int(accrual["unit_days"])
    shortfall_unit_days = max(0, committed_unit_days - actual_unit_days)
    fee_bps = int(row["shortfall_fee_bps"])
    rate_cents = _storage_rate_cents(
        conn,
        customer_code=customer_code,
        customer_id=int(row["customer_id"]),
        window_start=window_start,
        window_end=window_end,
        unit_days=actual_unit_days,
    )
    fee_cents: int | None
    if shortfall_unit_days == 0 or fee_bps == 0:
        fee_cents = 0
    elif rate_cents is None:
        fee_cents = None
    else:
        # Half-up: (shortfall * rate * bps) / 10000 exact cents.
        fee_cents = (shortfall_unit_days * rate_cents * fee_bps + 5000) // 10000
    return {
        "contract_number": row["number"],
        "customer_code": customer_code,
        "month": f"{month_start.year:04d}-{month_start.month:02d}",
        "window_start": format_date(window_start),
        "window_end": format_date(window_end),
        "covered_days": covered_days,
        "committed_units_per_month": committed_units,
        "committed_unit_days": committed_unit_days,
        "actual_unit_days": actual_unit_days,
        "shortfall_unit_days": shortfall_unit_days,
        "fulfilment_bp": (
            min(10000, actual_unit_days * 10000 // committed_unit_days)
            if committed_unit_days
            else None
        ),
        "storage_rate_cents_per_unit_day": rate_cents,
        "shortfall_fee_bps": fee_bps,
        "shortfall_fee_cents": fee_cents,
        "shortfall_fee_display": (format_money(fee_cents) if fee_cents is not None else None),
    }


def contracts_summary(conn: sqlite3.Connection, *, on_date: str | None = None) -> dict[str, Any]:
    """Portfolio counts by status plus active contracts ending soon.

    ``expiring`` lists active contracts whose window ends within 90
    days of ``on_date`` (default today), soonest first, so renewals
    are drafted before coverage lapses.
    """
    require_contracts_schema(conn)
    day = require_date(on_date, field="on date") if on_date is not None else today_utc()
    counts = {
        str(row["status"]): int(row["n"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM customer_contracts GROUP BY status"
        ).fetchall()
    }
    horizon = date.fromordinal(min(date.max.toordinal(), day.toordinal() + 90))
    expiring = [
        _present(conn, row)
        for row in conn.execute(
            "SELECT * FROM customer_contracts WHERE status = 'active' "
            "AND valid_to >= ? AND valid_to <= ? ORDER BY valid_to, id",
            (format_date(day), format_date(horizon)),
        ).fetchall()
    ]
    for entry in expiring:
        entry["days_remaining"] = (parse_date(str(entry["valid_to"]), field="valid to") - day).days
    return {
        "on_date": format_date(day),
        "counts": {
            status: counts.get(status, 0) for status in ("draft", "active", "expired", "cancelled")
        },
        "expiring": expiring,
    }
