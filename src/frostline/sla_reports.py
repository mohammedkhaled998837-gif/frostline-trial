"""SLA evaluation, breach reporting, and the customer portal bundle.

Evaluation is computed from operational records, never stored:
dispatch punctuality against the promised time (``requested_ship_at``,
or creation plus contracted lead hours), lead-time compliance, fill
rate, OTIF compared to target with exact integer arithmetic, and
excursion exposure — minutes overlapping the period in chambers where
the customer *currently* holds stock (placement is current, not
historical, and the report says so).

A customer with no configured service level has no targets, so they
are not judged: no breaches, ``met`` reads ``None`` with
``status="not_configured"``, and the breach report counts them
separately instead of as met or breached. Their factual order and
exposure numbers still show; only the verdict is withheld.

The portal bundle is a directory a customer can be sent as-is: a JSON
document, CSV extracts (stock, open orders, invoices, SLA summary),
and a manifest with SHA-256 checksums for every file.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog import require_customer
from frostline.sla import format_percent_bp, get_service_level, period_bounds
from frostline.sla_schema import require_sla_schema
from frostline.timeutil import now_ts, parse_ts

Connection = sqlite3.Connection
Record = dict[str, Any]

OPEN_ORDER_STATUSES = ("draft", "confirmed", "picking", "packed", "shipped")
DUE_ORDER_STATUSES = ("confirmed", "picking", "packed", "shipped", "delivered")


def _exposure(conn: Connection, customer_id: int, start_ts: str, end_ts: str) -> Record:
    chambers = conn.execute(
        "SELECT c.id, c.code, COALESCE(SUM(s.qty_units), 0) AS units "
        "FROM stock s JOIN lots l ON l.id = s.lot_id "
        "JOIN products p ON p.id = l.product_id "
        "JOIN locations loc ON loc.id = s.location_id "
        "JOIN chambers c ON c.id = loc.chamber_id "
        "WHERE p.customer_id = ? AND s.qty_units > 0 GROUP BY c.id, c.code",
        (customer_id,),
    ).fetchall()
    period_start = parse_ts(start_ts)
    period_end = parse_ts(end_ts)
    now = parse_ts(now_ts())
    per_chamber: list[Record] = []
    total_minutes = 0
    exposed_units = 0
    for chamber in chambers:
        minutes = 0
        excursions = 0
        for row in conn.execute(
            "SELECT started_at, ended_at FROM excursions WHERE chamber_id = ? "
            "AND started_at < ? AND (ended_at = '' OR ended_at > ?)",
            (int(chamber["id"]), end_ts, start_ts),
        ):
            begin = max(parse_ts(str(row["started_at"])), period_start)
            finish = (
                min(parse_ts(str(row["ended_at"])), period_end)
                if row["ended_at"]
                else min(now, period_end)
            )
            if finish > begin:
                minutes += int((finish - begin).total_seconds() // 60)
                excursions += 1
        if minutes:
            exposed_units += int(chamber["units"])
        total_minutes += minutes
        per_chamber.append(
            {
                "chamber_code": str(chamber["code"]),
                "stock_units": int(chamber["units"]),
                "excursion_count": excursions,
                "exposure_minutes": minutes,
            }
        )
    return {
        "exposure_minutes": total_minutes,
        "exposed_units": exposed_units,
        "chambers": per_chamber,
        "placement_basis": "current stock placement",
    }


def _breaches(level: Record, orders: Record, exposure: Record) -> list[Record]:
    if not level["configured"]:
        return []
    breaches: list[Record] = []
    target_bp = int(level["otif_target_bp"])
    dispatched = int(orders["dispatched_orders"])
    if dispatched and int(orders["otif_orders"]) * 10000 < target_bp * dispatched:
        gap_bp = target_bp - int(orders["otif_bp"] or 0)
        breaches.append(
            {
                "kind": "otif",
                "severity": "critical" if gap_bp > 1000 else "major" if gap_bp > 500 else "minor",
                "detail": (
                    f"OTIF {format_percent_bp(int(orders['otif_bp'] or 0))} "
                    f"below target {format_percent_bp(target_bp)} "
                    f"({orders['otif_orders']}/{dispatched} orders)"
                ),
            }
        )
    tolerance = int(level["excursion_tolerance_minutes"])
    minutes = int(exposure["exposure_minutes"])
    if minutes > tolerance:
        breaches.append(
            {
                "kind": "excursion_exposure",
                "severity": "critical" if minutes > 2 * tolerance else "major",
                "detail": (
                    f"excursion exposure {minutes} minutes exceeds "
                    f"tolerance {tolerance} minutes "
                    f"({exposure['exposed_units']} units in affected chambers)"
                ),
            }
        )
    breaches.extend(
        {
            "kind": "late_open_order",
            "severity": "major",
            "detail": (
                f"order {order['reference']} still {order['status']} "
                f"past promised ship time {order['requested_ship_at']}"
            ),
        }
        for order in orders["late_open_orders"]
    )
    return breaches


def evaluate_customer(conn: Connection, customer_code: str, *, start: str, end: str) -> Record:
    """Evaluate one customer's SLA over an inclusive date period."""
    require_sla_schema(conn)
    first, last, start_ts, end_ts = period_bounds(start, end)
    customer = require_customer(conn, customer_code)
    level = get_service_level(conn, str(customer["code"]))
    orders = _order_metrics(
        conn,
        int(customer["id"]),
        start_ts,
        end_ts,
        level["dispatch_lead_hours"],
    )
    exposure = _exposure(conn, int(customer["id"]), start_ts, end_ts)
    breaches = _breaches(level, orders, exposure)
    configured = bool(level["configured"])
    return {
        "customer_code": str(customer["code"]),
        "customer_name": str(customer["name"]),
        "period_start": first.isoformat(),
        "period_end": last.isoformat(),
        "service_level": level,
        "orders": orders,
        "excursion_exposure": exposure,
        "breaches": breaches,
        "breach_count": len(breaches),
        "configured": configured,
        "status": "not_configured" if not configured else "breached" if breaches else "met",
        "met": (not breaches) if configured else None,
    }


def breach_report(conn: Connection, *, start: str, end: str, only_breaches: bool = True) -> Record:
    """Evaluate every non-closed customer; list breaches with severity.

    Only configured customers are judged: ``customers_evaluated`` and
    ``customers_met`` count those, while customers with no service
    level are counted in ``customers_not_configured`` and never appear
    as met or breached.
    """
    require_sla_schema(conn)
    period_bounds(start, end)
    customers = conn.execute(
        "SELECT code FROM customers WHERE status <> 'closed' ORDER BY code"
    ).fetchall()
    evaluations = [
        evaluate_customer(conn, str(row["code"]), start=start, end=end) for row in customers
    ]
    rows: list[Record] = []
    for evaluation in evaluations:
        rows.extend(
            {
                "customer_code": evaluation["customer_code"],
                "kind": breach["kind"],
                "severity": breach["severity"],
                "detail": breach["detail"],
            }
            for breach in evaluation["breaches"]
        )
    severity_rank = {"critical": 0, "major": 1, "minor": 2}
    rows.sort(key=lambda r: (severity_rank[str(r["severity"])], str(r["customer_code"])))
    judged = [e for e in evaluations if e["configured"]]
    return {
        "period_start": start,
        "period_end": end,
        "customers_total": len(evaluations),
        "customers_evaluated": len(judged),
        "customers_met": sum(1 for e in judged if e["met"]),
        "customers_not_configured": len(evaluations) - len(judged),
        "breach_count": len(rows),
        "breaches": rows,
        "evaluations": [] if only_breaches else evaluations,
    }


# Order metrics live in sla_order_metrics; re-exported so callers
# keep one SLA reporting surface.
from frostline.sla_order_metrics import _bp, _order_metrics  # noqa: E402,F401

# The portal bundle lives in sla_portal; re-exported so callers keep
# one SLA reporting surface.
from frostline.sla_portal import export_portal_bundle, verify_portal_bundle  # noqa: E402

__all__ = [
    "DUE_ORDER_STATUSES",
    "OPEN_ORDER_STATUSES",
    "breach_report",
    "evaluate_customer",
    "export_portal_bundle",
    "verify_portal_bundle",
]
