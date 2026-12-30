"""Storage accrual and charge calculation for cold-storage customers.

All money is integer cents and tax rates are basis points, so a charge
is exact and reproducible from the movement ledger. Rate cards live
in ``billing_rates`` and are re-exported here; this module prices a
period with them:

* **Storage accrual** reconstructs daily on-hand quantities from the
  ``movements`` ledger instead of trusting today's stock table, so a
  past period prices what was actually stored during that period.
* **Tempering charges** for jobs completed in the period join the
  same preview (see ``tempering_billing``); each job is claimed by
  exactly one live invoice when that invoice persists.

The ledger convention warehouse-wide is a signed delta attributed to
exactly one location, so the reconstruction simply sums signed
quantities: receiving and putaway add, picking, disposal, and returns
out of the building subtract, a cancelled order's return adds back,
moves and quarantine transfers write a ``-qty``/``+qty`` pair that
nets to zero (the goods are still stored, and still billed), and
count/adjust corrections carry their sign. The one exception is
``ship``: units leave storage at pick time, and the ship row records
the staging-to-carrier leg with no location, so it is excluded here
rather than decrementing the same units twice.

A lot's balance is clamped at zero after each day so a duplicated
outbound row can never produce negative storage charges. The daily
snapshot is end-of-day: units received on a day are charged for that
day, units shipped on a day are not.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline.billing_rates import (
    MAX_PERIOD_DAYS,
    _parse_period,
    create_rate_card,
    deactivate_rate_card,
    get_customer,
    get_rate_card,
    list_rate_cards,
    resolve_rate_card,
)
from frostline.timeutil import format_date, parse_date

__all__ = [
    "MAX_PERIOD_DAYS",
    "create_rate_card",
    "deactivate_rate_card",
    "get_customer",
    "get_rate_card",
    "handling_quantities",
    "list_rate_cards",
    "preview_charges",
    "resolve_rate_card",
    "storage_accrual",
]

# The order-shipping leg (kind ``ship`` with both locations NULL) is
# excluded from storage accrual: those units already left storage at
# pick time, so counting the leg would subtract them twice. A manual
# ``ship`` removal names its source location and is the moment the
# units actually leave, so it contributes its signed quantity like
# every other movement (see ``docs/data-model.md``).


def _movement_delta(
    kind: str, qty_units: int, from_location_id: object, to_location_id: object
) -> int:
    if kind == "ship" and from_location_id is None and to_location_id is None:
        return 0
    return qty_units


def storage_accrual(
    conn: sqlite3.Connection, *, customer_code: str, period_start: str, period_end: str
) -> dict[str, Any]:
    """Reconstruct unit-days stored for a customer over a period.

    Returns the total plus a per-lot breakdown with opening and
    closing units, so an invoice line can be explained lot by lot.
    """
    customer = get_customer(conn, customer_code)
    start, end = _parse_period(period_start, period_end)
    lots = conn.execute(
        "SELECT lots.id AS lot_id, lots.lot_code, products.sku "
        "FROM lots JOIN products ON products.id = lots.product_id "
        "WHERE products.customer_id = ? ORDER BY lots.id",
        (int(customer["id"]),),
    ).fetchall()
    movements = conn.execute(
        "SELECT movements.lot_id, movements.kind, movements.qty_units, "
        "movements.from_location_id, movements.to_location_id, "
        "substr(movements.created_at, 1, 10) AS day "
        "FROM movements JOIN lots ON lots.id = movements.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "WHERE products.customer_id = ? AND substr(movements.created_at, 1, 10) <= ? "
        "ORDER BY movements.lot_id, day, movements.id",
        (int(customer["id"]), format_date(end)),
    ).fetchall()

    # Aggregate each lot's movements into per-day deltas, then walk the
    # segments between event days instead of iterating every calendar
    # day for every lot.
    daily: dict[int, dict[date, int]] = {}
    for movement in movements:
        delta = _movement_delta(
            str(movement["kind"]),
            int(movement["qty_units"]),
            movement["from_location_id"],
            movement["to_location_id"],
        )
        if delta == 0:
            continue
        day = parse_date(str(movement["day"]), field="movement date")
        lot_days = daily.setdefault(int(movement["lot_id"]), {})
        lot_days[day] = lot_days.get(day, 0) + delta

    lot_rows: list[dict[str, Any]] = []
    total_unit_days = 0
    for lot in lots:
        lot_id = int(lot["lot_id"])
        events = daily.get(lot_id, {})
        balance = max(0, sum(delta for day, delta in events.items() if day < start))
        opening = balance
        unit_days = 0
        cursor = start
        for day in sorted(day for day in events if start <= day <= end):
            if day > cursor:
                unit_days += balance * (day - cursor).days
            balance = max(0, balance + events[day])
            unit_days += balance  # end-of-day snapshot for the event day
            cursor = date.fromordinal(day.toordinal() + 1)
        if cursor <= end:
            unit_days += balance * ((end - cursor).days + 1)
        if unit_days or opening or balance:
            lot_rows.append(
                {
                    "lot_id": lot_id,
                    "lot_code": lot["lot_code"],
                    "sku": lot["sku"],
                    "opening_units": opening,
                    "closing_units": balance,
                    "unit_days": unit_days,
                }
            )
        total_unit_days += unit_days
    return {
        "customer_code": customer["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "days": (end - start).days + 1,
        "unit_days": total_unit_days,
        "lots": lot_rows,
    }


def handling_quantities(
    conn: sqlite3.Connection, *, customer_code: str, period_start: str, period_end: str
) -> dict[str, Any]:
    """Billable handling volumes for a period.

    Receiving and picking units come from timestamped ``receive`` and
    ``pick`` movements (receipt lines carry no per-line timestamp, so
    they cannot price a period honestly). Opening balance is its own
    ``opening`` kind and is not receiving: it joins the receiving
    volume only where the operator chose ``charge_receiving`` when the
    balance was entered. Shipped orders are orders in
    shipped/delivered status whose ``shipped_at`` falls in the period.
    """
    customer = get_customer(conn, customer_code)
    start, end = _parse_period(period_start, period_end)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN movements.kind = 'receive' "
        "OR (movements.kind = 'opening' AND movements.charge_receiving = 1) "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) AS receiving_units, "
        "COALESCE(SUM(CASE WHEN movements.kind = 'opening' "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) AS opening_units, "
        "COALESCE(SUM(CASE WHEN movements.kind = 'opening' "
        "AND movements.charge_receiving = 1 "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) "
        "AS opening_charged_units, "
        "COALESCE(SUM(CASE WHEN movements.kind = 'pick' "
        "THEN ABS(movements.qty_units) ELSE 0 END), 0) AS picking_units "
        "FROM movements JOIN lots ON lots.id = movements.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "WHERE products.customer_id = ? "
        "AND substr(movements.created_at, 1, 10) BETWEEN ? AND ?",
        (int(customer["id"]), format_date(start), format_date(end)),
    ).fetchone()
    shipped = conn.execute(
        "SELECT COUNT(*) AS n FROM orders WHERE customer_id = ? "
        "AND status IN ('shipped', 'delivered') "
        "AND substr(shipped_at, 1, 10) BETWEEN ? AND ?",
        (int(customer["id"]), format_date(start), format_date(end)),
    ).fetchone()
    return {
        "customer_code": customer["code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "receiving_units": int(row["receiving_units"]),
        "opening_units": int(row["opening_units"]),
        "opening_charged_units": int(row["opening_charged_units"]),
        "picking_units": int(row["picking_units"]),
        "shipped_orders": int(shipped["n"]),
    }


# Charge preview lives in billing_preview (split for size), which
# imports storage_accrual and handling_quantities from this module;
# the re-export therefore has to come after those definitions.
from frostline.billing_preview import charge_line as charge_line  # noqa: E402, PLC0414
from frostline.billing_preview import (  # noqa: E402
    handling_charge_lines as handling_charge_lines,  # noqa: PLC0414
)
from frostline.billing_preview import preview_charges  # noqa: E402
