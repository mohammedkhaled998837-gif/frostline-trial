"""Presentation and cost report for delivery routes.

Row shaping for routes and stops lives here so the service module
stays about transitions; the cost report is a read-only aggregation
over the same tables. The on-time, exceptions, and temperature
reports live in :mod:`frostline.transport_report_stats` and are
re-exported below.

Money stays exact integer cents. A per-stop or per-unit figure is a
single half-up rounding of the exact total, named as such in the
report, never a float.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.errors import NotFoundError, ValidationError
from frostline.transport_schema import require_transport_schema
from frostline.validation import require_code, require_period

Record = dict[str, Any]

ROUTE_STATUSES = ("planned", "in_progress", "completed", "cancelled")
STOP_STATUSES = ("pending", "arrived", "delivered", "failed")
EXCEPTION_KINDS = ("short", "damaged", "refused", "late", "other")

_ROUTE_SELECT = "SELECT * FROM transport_routes"
_STOP_SELECT = (
    "SELECT s.*, o.reference AS order_reference, o.status AS order_status, "
    "c.code AS customer_code FROM transport_stops s "
    "JOIN orders o ON o.id = s.order_id "
    "JOIN customers c ON c.id = o.customer_id"
)


def route_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    """Resolve a route by number or raise a typed not-found."""
    cleaned = require_code(number, field="route number")
    row = conn.execute(f"{_ROUTE_SELECT} WHERE number = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("transport route", cleaned)
    return row  # type: ignore[no-any-return]


def stop_rows(conn: sqlite3.Connection, route_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(f"{_STOP_SELECT} WHERE s.route_id = ? ORDER BY s.sequence", (route_id,))
    )


def stop_dict(row: sqlite3.Row) -> Record:
    received = row["received_qty"]
    expected = int(row["expected_qty"])
    return {
        "sequence": int(row["sequence"]),
        "order_reference": str(row["order_reference"]),
        "order_status": str(row["order_status"]),
        "customer_code": str(row["customer_code"]),
        "status": str(row["status"]),
        "planned_at": str(row["planned_at"]),
        "arrived_at": str(row["arrived_at"]),
        "departed_at": str(row["departed_at"]),
        "expected_qty": expected,
        "received_qty": None if received is None else int(received),
        "short_qty": None if received is None else max(expected - int(received), 0),
        "signature_name": str(row["signature_name"]),
        "exception_kind": str(row["exception_kind"]),
        "exception_note": str(row["exception_note"]),
        "note": str(row["note"]),
    }


def total_cost_cents(row: sqlite3.Row) -> int:
    return int(row["fuel_cents"]) + int(row["tolls_cents"]) + int(row["driver_cents"])


def route_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> Record:
    stops = [stop_dict(stop) for stop in stop_rows(conn, int(row["id"]))]
    delivered = [stop for stop in stops if stop["status"] == "delivered"]
    return {
        "number": str(row["number"]),
        "route_date": str(row["route_date"]),
        "vehicle_plate": str(row["vehicle_plate"]),
        "driver_name": str(row["driver_name"]),
        "status": str(row["status"]),
        "planned_depart_at": str(row["planned_depart_at"]),
        "departed_at": str(row["departed_at"]),
        "completed_at": str(row["completed_at"]),
        "cancelled_at": str(row["cancelled_at"]),
        "cancel_reason": str(row["cancel_reason"]),
        "temp_min_milli": row["temp_min_milli"],
        "temp_max_milli": row["temp_max_milli"],
        "fuel_cents": int(row["fuel_cents"]),
        "tolls_cents": int(row["tolls_cents"]),
        "driver_cents": int(row["driver_cents"]),
        "total_cost_cents": total_cost_cents(row),
        "stop_count": len(stops),
        "delivered_stops": len(delivered),
        "failed_stops": sum(1 for stop in stops if stop["status"] == "failed"),
        "expected_qty": sum(int(stop["expected_qty"]) for stop in stops),
        "received_qty": sum(int(stop["received_qty"] or 0) for stop in stops),
        "note": str(row["note"]),
        "created_at": str(row["created_at"]),
        "stops": stops,
    }


def get_route(conn: sqlite3.Connection, number: str) -> Record:
    require_transport_schema(conn)
    return route_dict(conn, route_row(conn, number))


def list_routes(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> list[Record]:
    require_transport_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        if status not in ROUTE_STATUSES:
            raise ValidationError(
                f"status must be one of: {', '.join(ROUTE_STATUSES)}; got {status!r}"
            )
        clauses.append("status = ?")
        params.append(status)
    if since is not None or until is not None:
        start, end = require_period(since or until, until or since, max_label="transport")
        clauses.append("route_date BETWEEN ? AND ?")
        params.extend([start.isoformat(), end.isoformat()])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(f"{_ROUTE_SELECT} {where} ORDER BY route_date, number", params).fetchall()
    return [route_dict(conn, row) for row in rows]


def _half_up(total: int, divisor: int) -> int | None:
    if divisor <= 0:
        return None
    return (2 * total + divisor) // (2 * divisor)


def _period_routes(
    conn: sqlite3.Connection, since: str | None, until: str | None
) -> list[sqlite3.Row]:
    require_transport_schema(conn)
    if since is None and until is None:
        return list(
            conn.execute(f"{_ROUTE_SELECT} WHERE status <> 'cancelled' ORDER BY route_date, number")
        )
    start, end = require_period(since or until, until or since, max_label="transport")
    return list(
        conn.execute(
            f"{_ROUTE_SELECT} WHERE status <> 'cancelled' "
            "AND route_date BETWEEN ? AND ? ORDER BY route_date, number",
            (start.isoformat(), end.isoformat()),
        )
    )


def cost_report(
    conn: sqlite3.Connection, *, since: str | None = None, until: str | None = None
) -> Record:
    """Route costs with per-stop, per-order, and per-unit figures."""
    routes: list[Record] = []
    for row in _period_routes(conn, since, until):
        detail = route_dict(conn, row)
        total = int(detail["total_cost_cents"])
        stops = int(detail["stop_count"])
        delivered = int(detail["delivered_stops"])
        received = int(detail["received_qty"])
        routes.append(
            {
                "number": detail["number"],
                "route_date": detail["route_date"],
                "vehicle_plate": detail["vehicle_plate"],
                "driver_name": detail["driver_name"],
                "status": detail["status"],
                "fuel_cents": detail["fuel_cents"],
                "tolls_cents": detail["tolls_cents"],
                "driver_cents": detail["driver_cents"],
                "total_cost_cents": total,
                "stop_count": stops,
                "delivered_stops": delivered,
                "received_qty": received,
                "cost_per_stop_cents": _half_up(total, stops),
                "cost_per_delivered_order_cents": _half_up(total, delivered),
                "cost_per_received_unit_cents": _half_up(total, received),
            }
        )
    total_cost = sum(int(route["total_cost_cents"]) for route in routes)
    total_stops = sum(int(route["stop_count"]) for route in routes)
    total_delivered = sum(int(route["delivered_stops"]) for route in routes)
    total_received = sum(int(route["received_qty"]) for route in routes)
    return {
        "since": since or "",
        "until": until or "",
        "route_count": len(routes),
        "total_cost_cents": total_cost,
        "stop_count": total_stops,
        "delivered_stops": total_delivered,
        "received_qty": total_received,
        "cost_per_stop_cents": _half_up(total_cost, total_stops),
        "cost_per_delivered_order_cents": _half_up(total_cost, total_delivered),
        "cost_per_received_unit_cents": _half_up(total_cost, total_received),
        "rounding": "half-up of the exact cent total, once",
        "routes": routes,
    }


from frostline.transport_report_stats import exceptions_report as exceptions_report  # noqa: E402, PLC0414
from frostline.transport_report_stats import on_time_report as on_time_report  # noqa: E402, PLC0414
from frostline.transport_report_stats import temp_report as temp_report  # noqa: E402, PLC0414
