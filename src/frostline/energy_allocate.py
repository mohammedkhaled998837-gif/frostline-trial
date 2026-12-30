"""Energy cost allocation to customers by stored unit-days.

Split from :mod:`frostline.energy_allocation` (which owns tariffs
and the unit-day reconstruction) so each module stays reviewable.
Each meter's period cost is shared across customers in proportion
to the unit-days they stored in the metered chambers, in whole
cents by the largest-remainder method, so allocated cents sum to
the meter's cost exactly. Cost with no stored unit-days behind it
is reported as unallocated rather than spread over nobody.
"""

from __future__ import annotations

from frostline.energy import (
    consumption_between,
    format_kwh,
    list_meters,
    meter_dict,
    meter_readings,
    meter_row,
    parse_period,
)
from frostline.energy_allocation import (
    Connection,
    Record,
    _largest_remainder,
    _scope_chambers,
    _unit_days,
    cost_cents,
    resolve_tariff,
)
from frostline.energy_schema import require_energy_schema
from frostline.timeutil import format_date


def allocate_energy_cost(
    conn: Connection,
    *,
    period_start: str,
    period_end: str,
    tariff_code: str | None = None,
    meter_code: str | None = None,
) -> Record:
    """Share metered energy cost across customers by unit-days.

    Every meter with readings in scope is priced at the resolved
    tariff and split over the customers who stored in its chambers
    during the period; per-customer rows aggregate across meters.
    ``allocated_cents + unallocated_cents == total_cost_cents``
    always, and each meter row carries its coverage honesty.
    """
    require_energy_schema(conn)
    start, end = parse_period(period_start, period_end)
    tariff = resolve_tariff(conn, period_start=start, tariff_code=tariff_code)
    if meter_code is not None:
        meter_records = [meter_dict(meter_row(conn, meter_code))]
    else:
        meter_records = list_meters(conn, limit=1000)
    meter_rows: list[Record] = []
    customer_totals: dict[str, Record] = {}
    total_consumption = 0
    total_cost = 0
    total_allocated = 0
    for meter in meter_records:
        consumption = consumption_between(meter_readings(conn, int(meter["id"])), start, end)
        milli = int(consumption["consumption_milli_kwh"])
        cost = cost_cents(milli, int(tariff["cents_per_kwh"]))
        chambers = _scope_chambers(conn, meter)
        chamber_ids = [int(chamber["id"]) for chamber in chambers]
        weights, _by_chamber = _unit_days(conn, start, end, chamber_ids)
        shares = _largest_remainder(cost, weights)
        allocated = sum(shares.values()) if sum(weights.values()) else 0
        allocations: list[Record] = [
            {
                "customer_code": code,
                "unit_days": weights[code],
                "allocated_cents": shares[code],
            }
            for code in sorted(weights)
        ]
        for row in allocations:
            blank: Record = {
                "customer_code": row["customer_code"],
                "unit_days": 0,
                "allocated_cents": 0,
            }
            entry = customer_totals.setdefault(str(row["customer_code"]), blank)
            entry["unit_days"] = int(entry["unit_days"]) + int(row["unit_days"])
            entry["allocated_cents"] = int(entry["allocated_cents"]) + int(row["allocated_cents"])
        total_consumption += milli
        total_cost += cost
        total_allocated += allocated
        meter_rows.append(
            {
                "meter_code": meter["code"],
                "scope": meter["scope"],
                "chamber_code": meter["chamber_code"],
                "site_code": meter["site_code"],
                "chambers": [str(chamber["code"]) for chamber in chambers],
                "consumption_milli_kwh": milli,
                "consumption_kwh": format_kwh(milli),
                "cost_cents": cost,
                "allocated_cents": allocated,
                "unallocated_cents": cost - allocated,
                "unit_days": sum(weights.values()),
                "complete": consumption["complete"],
                "coverage_from": consumption["coverage_from"],
                "coverage_to": consumption["coverage_to"],
                "allocations": allocations,
            }
        )
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "days": (end - start).days + 1,
        "tariff_code": tariff["code"],
        "cents_per_kwh": tariff["cents_per_kwh"],
        "total_consumption_milli_kwh": total_consumption,
        "total_consumption_kwh": format_kwh(total_consumption),
        "total_cost_cents": total_cost,
        "allocated_cents": total_allocated,
        "unallocated_cents": total_cost - total_allocated,
        "meters": meter_rows,
        "customers": [customer_totals[code] for code in sorted(customer_totals)],
    }
