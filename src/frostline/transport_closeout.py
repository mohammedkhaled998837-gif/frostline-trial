"""Route closeout: exact costs, completion, and cancellation.

Costs are exact integer cents by kind and may be recorded on any
live route; completion requires every stop closed, and only a
planned route can be cancelled. Route planning, departure, and
temperature checks live in :mod:`frostline.transport`, which
re-exports these functions.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.transport_common import Record, _audit, _last_event_at, _moment, _resolve_costs
from frostline.transport_reports import route_dict, route_row, stop_rows
from frostline.transport_schema import require_transport_schema
from frostline.validation import optional_text


def set_costs(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    fuel_cents: int | None = None,
    tolls_cents: int | None = None,
    driver_cents: int | None = None,
    actor: str | None = None,
) -> Record:
    """Record exact route costs by kind; omitted kinds keep their value."""
    require_transport_schema(conn)
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) == "cancelled":
            raise StateError(f"route {route['number']} is cancelled")
        fuel, tolls, driver = _resolve_costs(route, fuel_cents, tolls_cents, driver_cents)
        conn.execute(
            "UPDATE transport_routes SET fuel_cents = ?, tolls_cents = ?, "
            "driver_cents = ? WHERE id = ?",
            (fuel, tolls, driver, int(route["id"])),
        )
        _audit(
            conn,
            actor,
            "route.costs",
            str(route["number"]),
            {"fuel_cents": fuel, "tolls_cents": tolls, "driver_cents": driver},
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


def complete_route(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    at: str | None = None,
    fuel_cents: int | None = None,
    tolls_cents: int | None = None,
    driver_cents: int | None = None,
    actor: str | None = None,
) -> Record:
    """Complete an in-progress route once every stop is closed."""
    require_transport_schema(conn)
    moment = _moment(at, field="completion time")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "in_progress":
            raise StateError(
                f"route {route['number']} is {route['status']}; only an "
                "in-progress route can complete"
            )
        open_stops = [
            int(stop["sequence"])
            for stop in stop_rows(conn, int(route["id"]))
            if str(stop["status"]) in ("pending", "arrived")
        ]
        if open_stops:
            raise StateError(
                f"route {route['number']} still has open stops: "
                + ", ".join(str(seq) for seq in open_stops)
            )
        if moment < _last_event_at(conn, route):
            raise ValidationError("completion time precedes the previous event on the route")
        fuel, tolls, driver = _resolve_costs(route, fuel_cents, tolls_cents, driver_cents)
        conn.execute(
            "UPDATE transport_routes SET status = 'completed', completed_at = ?, "
            "fuel_cents = ?, tolls_cents = ?, driver_cents = ? WHERE id = ?",
            (moment, fuel, tolls, driver, int(route["id"])),
        )
        _audit(
            conn,
            actor,
            "route.complete",
            str(route["number"]),
            {"completed_at": moment, "total_cost_cents": fuel + tolls + driver},
        )
        return route_dict(conn, route_row(conn, str(route["number"])))


def cancel_route(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    reason: str | None = None,
    actor: str | None = None,
) -> Record:
    """Cancel a planned route, freeing its orders for another route."""
    require_transport_schema(conn)
    cleaned = optional_text(reason, field="cancel reason")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "planned":
            raise StateError(
                f"route {route['number']} is {route['status']}; only a planned "
                "route can be cancelled"
            )
        conn.execute(
            "UPDATE transport_routes SET status = 'cancelled', cancelled_at = ?, "
            "cancel_reason = ? WHERE id = ?",
            (now_ts(), cleaned, int(route["id"])),
        )
        _audit(conn, actor, "route.cancel", str(route["number"]), {"reason": cleaned})
        return route_dict(conn, route_row(conn, str(route["number"])))
