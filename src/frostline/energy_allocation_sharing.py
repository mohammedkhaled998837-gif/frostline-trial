"""Sharing inputs for energy cost allocation and efficiency.

Split from :mod:`frostline.energy_allocation` (which owns tariffs)
so each module stays reviewable; re-exported there so callers see
one energy allocation module. Unit-days are reconstructed from the
movement ledger with the same end-of-day snapshot and per-lot zero
clamp storage billing uses, and whole cents are split by the
largest-remainder method so shares sum to the meter's cost exactly.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.timeutil import format_date, parse_date

Connection = sqlite3.Connection
Record = dict[str, Any]


def _unit_days(
    conn: Connection, start: date, end: date, chamber_ids: list[int]
) -> tuple[dict[str, int], dict[int, int]]:
    """Unit-days per customer and per chamber over a period.

    Reconstructed lot by lot from the movement ledger: each signed
    delta is attributed to its one location's chamber, balances
    clamp at zero per lot and chamber, and each day counts its
    end-of-day balance — the storage-billing convention, split by
    chamber so a move shifts later days to the destination.
    """
    if not chamber_ids:
        return {}, {}
    placeholders = ", ".join("?" for _ in chamber_ids)
    rows = conn.execute(
        # Placeholders below are generated '?' marks only, never values.
        "SELECT movements.lot_id, customers.code AS customer_code, "  # noqa: S608
        "locations.chamber_id, movements.qty_units, "
        "substr(movements.created_at, 1, 10) AS day "
        "FROM movements "
        "JOIN lots ON lots.id = movements.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "JOIN locations ON locations.id = "
        "COALESCE(movements.to_location_id, movements.from_location_id) "
        f"WHERE locations.chamber_id IN ({placeholders}) "
        "AND substr(movements.created_at, 1, 10) <= ? "
        "ORDER BY movements.lot_id, locations.chamber_id, day, movements.id",
        (*chamber_ids, format_date(end)),
    ).fetchall()
    daily: dict[tuple[int, int], dict[date, int]] = {}
    owners: dict[tuple[int, int], str] = {}
    for row in rows:
        key = (int(row["lot_id"]), int(row["chamber_id"]))
        owners[key] = str(row["customer_code"])
        day = parse_date(str(row["day"]), field="movement date")
        lot_days = daily.setdefault(key, {})
        lot_days[day] = lot_days.get(day, 0) + int(row["qty_units"])
    by_customer: dict[str, int] = {}
    by_chamber: dict[int, int] = {}
    for (lot_id, chamber_id), events in daily.items():
        balance = max(0, sum(d for day, d in events.items() if day < start))
        unit_days = 0
        cursor = start
        for day in sorted(d for d in events if start <= d <= end):
            if day > cursor:
                unit_days += balance * (day - cursor).days
            balance = max(0, balance + events[day])
            unit_days += balance
            cursor = day + timedelta(days=1)
        if cursor <= end:
            unit_days += balance * ((end - cursor).days + 1)
        if unit_days:
            customer = owners[(lot_id, chamber_id)]
            by_customer[customer] = by_customer.get(customer, 0) + unit_days
            by_chamber[chamber_id] = by_chamber.get(chamber_id, 0) + unit_days
    return by_customer, by_chamber


def _scope_chambers(conn: Connection, meter: Record) -> list[sqlite3.Row]:
    """Chambers whose stored unit-days a meter's cost is shared over."""
    if meter["chamber_id"] is not None:
        return list(
            conn.execute(
                "SELECT id, code, kind FROM chambers WHERE id = ?",
                (int(meter["chamber_id"]),),
            )
        )
    return list(
        conn.execute(
            "SELECT id, code, kind FROM chambers WHERE site_id = ? ORDER BY code",
            (int(meter["site_id"]),),
        )
    )


def _largest_remainder(total_cents: int, weights: dict[str, int]) -> dict[str, int]:
    """Split whole cents by weight, reconciling to the cent."""
    total_weight = sum(weights.values())
    if total_cents == 0 or total_weight == 0:
        return dict.fromkeys(weights, 0)
    shares: dict[str, int] = {}
    remainders: list[tuple[int, str]] = []
    for code, weight in weights.items():
        exact = total_cents * weight
        shares[code] = exact // total_weight
        remainders.append((exact % total_weight, code))
    leftover = total_cents - sum(shares.values())
    for _remainder, code in sorted(remainders, key=lambda item: (-item[0], item[1])):
        if leftover == 0:
            break
        shares[code] += 1
        leftover -= 1
    return shares
