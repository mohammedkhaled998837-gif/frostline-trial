"""Planning: chamber capacity forecast from known inbound/outbound flow.

Read-only, like the rest of planning: a projection with its
assumptions stated, never a promise and never applied automatically.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.catalog_temperature import parse_allowed_chamber_kinds
from frostline.errors import ValidationError
from frostline.planning_common import _as_of_date
from frostline.timeutil import format_date
from frostline.validation import require_int_range


def capacity_forecast(
    conn: sqlite3.Connection,
    *,
    days: int,
    as_of: str | date | None = None,
    chamber_code: str | None = None,
) -> dict[str, Any]:
    """Project chamber utilization from known inbound and outbound flow.

    ``days`` (the forecast horizon) is operator/site planning
    policy: the caller states it explicitly, because no horizon is
    built in.

    Assumptions, stated plainly: inbound units are the unreceived
    remainder of expected/arrived/receiving receipt lines, landing on
    the receipt's expected date (overdue receipts land today); each
    line is assigned to a chamber whose kind the operator stated for
    that product (``allowed_chamber_kinds``), choosing the one with
    the most rated free capacity today, because putaway has not
    chosen a slot yet. No temperature-class table is consulted: a
    product whose allowed kinds were never stated, or whose stated
    kinds match no chamber in this forecast, is excluded from every
    chamber's projection and listed under ``excluded_inbound`` with
    its units and the reason, never silently placed. Outbound units
    are reserved allocations leaving on the
    order's requested ship date (undated orders leave tomorrow).
    Utilization is against rated capacity of active locations;
    uncapacitated units are reported separately and never inflate or
    hide the percentage. This is a planning projection, not a promise.
    """
    require_int_range(days, field="days", minimum=1, maximum=366)
    today = _as_of_date(as_of)
    horizon_end = today + timedelta(days=days - 1)

    # Capacity and occupancy are separate subqueries: joining locations
    # to stock directly would repeat each location's capacity once per
    # stock row and inflate the denominator.
    chambers = conn.execute(
        "SELECT chambers.id, chambers.code, chambers.kind, chambers.status, "
        "COALESCE((SELECT SUM(locations.capacity_units) FROM locations "
        "WHERE locations.chamber_id = chambers.id AND locations.status = 'active'), 0) "
        "AS capacity_units, "
        "COALESCE((SELECT SUM(stock.qty_units) FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE locations.chamber_id = chambers.id), 0) AS current_units, "
        "COALESCE((SELECT SUM(stock.qty_units) FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE locations.chamber_id = chambers.id "
        "AND locations.capacity_units = 0), 0) AS uncapacitated_units "
        "FROM chambers "
        "WHERE chambers.status != 'decommissioned' "
        "ORDER BY chambers.code"
    ).fetchall()
    if chamber_code:
        wanted = chamber_code.strip().upper()
        chambers = [row for row in chambers if row["code"] == wanted]
        if not chambers:
            raise ValidationError(f"chamber not found: {chamber_code!r}")

    inbound, excluded_inbound = _inbound_by_chamber(
        conn, chambers, today=today, horizon_end=horizon_end
    )
    outbound = _outbound_by_chamber(conn, chambers, today=today, horizon_end=horizon_end)

    chamber_plans: list[dict[str, Any]] = []
    for row in chambers:
        chamber_id = int(row["id"])
        capacity = int(row["capacity_units"])
        projected = int(row["current_units"])
        daily: list[dict[str, Any]] = []
        warnings: list[str] = []
        for offset in range(days):
            day = today + timedelta(days=offset)
            arrived = inbound[chamber_id].get(day, 0)
            left = outbound[chamber_id].get(day, 0)
            projected = max(0, projected + arrived - left)
            utilization = round(100 * projected / capacity, 1) if capacity > 0 else None
            daily.append(
                {
                    "date": format_date(day),
                    "inbound_units": arrived,
                    "outbound_units": left,
                    "projected_units": projected,
                    "utilization_percent": utilization,
                }
            )
            if utilization is not None and utilization > 100:
                warnings.append(
                    f"{row['code']} projected over capacity on {format_date(day)} ({utilization}%)"
                )
            elif utilization is not None and utilization > 90:
                warnings.append(
                    f"{row['code']} projected above 90% on {format_date(day)} ({utilization}%)"
                )
        chamber_plans.append(
            {
                "chamber_code": row["code"],
                "kind": row["kind"],
                "status": row["status"],
                "capacity_units": capacity,
                "current_units": int(row["current_units"]),
                "uncapacitated_units": int(row["uncapacitated_units"]),
                "peak_projected_units": max(item["projected_units"] for item in daily),
                "daily": daily,
                "warnings": warnings,
            }
        )
    return {
        "as_of": format_date(today),
        "days": days,
        "chambers": chamber_plans,
        "excluded_inbound": excluded_inbound,
        "summary": {
            "chambers": len(chamber_plans),
            "warnings": sum(len(plan["warnings"]) for plan in chamber_plans),
            "excluded_inbound_units": sum(int(entry["units"]) for entry in excluded_inbound),
        },
    }


def _inbound_by_chamber(
    conn: sqlite3.Connection,
    chambers: list[sqlite3.Row],
    *,
    today: date,
    horizon_end: date,
) -> tuple[dict[int, dict[date, int]], list[dict[str, Any]]]:
    """Unreceived receipt units per chamber per landing day.

    Placement follows each product's operator-stated
    ``allowed_chamber_kinds`` only. Lines that cannot be placed --
    kinds never stated, or no chamber in this forecast of a stated
    kind -- come back separately, labelled with the reason, instead
    of being projected into a chamber by a built-in table.
    """
    inbound: dict[int, dict[date, int]] = {int(row["id"]): {} for row in chambers}
    excluded: list[dict[str, Any]] = []
    free_today = {
        int(row["id"]): int(row["capacity_units"]) - int(row["current_units"]) for row in chambers
    }
    for row in conn.execute(
        "SELECT customers.code AS customer_code, products.sku, "
        "products.allowed_chamber_kinds, receipts.expected_at, "
        "SUM(receipt_lines.expected_qty - receipt_lines.received_qty "
        "- receipt_lines.damaged_qty) AS remaining "
        "FROM receipt_lines "
        "JOIN receipts ON receipts.id = receipt_lines.receipt_id "
        "JOIN products ON products.id = receipt_lines.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "WHERE receipts.status IN ('expected', 'arrived', 'receiving') "
        "GROUP BY products.id, receipts.expected_at "
        "HAVING remaining > 0 "
        "ORDER BY receipts.expected_at, customers.code, products.sku"
    ):
        kinds = parse_allowed_chamber_kinds(row["allowed_chamber_kinds"])
        compatible = [chamber for chamber in chambers if chamber["kind"] in kinds]
        if not compatible:
            excluded.append(
                {
                    "customer_code": row["customer_code"],
                    "sku": row["sku"],
                    "units": int(row["remaining"]),
                    "expected_at": row["expected_at"],
                    "allowed_chamber_kinds": list(kinds),
                    "allowed_chamber_kinds_stated": bool(kinds),
                    "reason": (
                        "allowed chamber kinds not stated for this product; "
                        "state them from the product specification before "
                        "these units can be projected"
                        if not kinds
                        else "no chamber in this forecast is of a kind stated "
                        f"for this product ({', '.join(kinds)})"
                    ),
                }
            )
            continue
        target = max(compatible, key=lambda ch: free_today[int(ch["id"])])
        stamp = str(row["expected_at"])[:10]
        landing = _as_of_date(stamp) if stamp else today
        landing = min(max(landing, today), horizon_end)
        bucket = inbound[int(target["id"])]
        bucket[landing] = bucket.get(landing, 0) + int(row["remaining"])
    return inbound, excluded


def _outbound_by_chamber(
    conn: sqlite3.Connection,
    chambers: list[sqlite3.Row],
    *,
    today: date,
    horizon_end: date,
) -> dict[int, dict[date, int]]:
    """Reserved allocation units per chamber per ship day."""
    outbound: dict[int, dict[date, int]] = {int(row["id"]): {} for row in chambers}
    for row in conn.execute(
        "SELECT locations.chamber_id, orders.requested_ship_at, "
        "SUM(allocations.qty_units) AS units "
        "FROM allocations "
        "JOIN order_lines ON order_lines.id = allocations.order_line_id "
        "JOIN orders ON orders.id = order_lines.order_id "
        "JOIN locations ON locations.id = allocations.location_id "
        "WHERE allocations.status = 'reserved' "
        "AND orders.status IN ('confirmed', 'picking') "
        "GROUP BY locations.chamber_id, orders.requested_ship_at"
    ):
        chamber_id = int(row["chamber_id"])
        if chamber_id not in outbound:
            continue
        stamp = str(row["requested_ship_at"])[:10]
        leaving = _as_of_date(stamp) if stamp else today + timedelta(days=1)
        leaving = min(max(leaving, today), horizon_end)
        bucket = outbound[chamber_id]
        bucket[leaving] = bucket.get(leaving, 0) + int(row["units"])
    return outbound
