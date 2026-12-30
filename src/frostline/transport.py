"""Outbound delivery routes: planning, departure, completion, costs.

A route is one vehicle's run on one date: stops in sequence, each
linked to an order. The route clock only moves forward — departure,
arrivals, proof of delivery, and completion cannot precede the
previous event — and every check runs inside the write transaction.

Proof of delivery records what the customer signed for (received
quantity, signature, exception) on the stop. It deliberately does
not mutate order fulfilment: picking and shipping stay in the order
ledger, and a short or refused delivery surfaces here and in the
exceptions report for the office to reconcile.

Costs are exact integer cents by kind. Temperature checks are
manual readings judged against the band recorded on the route.
A vehicle under a roadworthiness hold cannot be routed or
dispatched until the hold is released.

Stop lifecycle lives in :mod:`frostline.transport_stops`,
presentation and reports in :mod:`frostline.transport_reports`,
and route closeout (costs, completion, cancellation) in
:mod:`frostline.transport_closeout`; all are re-exported here.
"""

from __future__ import annotations

import sqlite3

from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.timeutil import now_ts
from frostline.transport_common import (
    Record,
    _audit,
    _last_event_at,
    _moment,
    _planned_moment,
)
from frostline.transport_reports import (
    EXCEPTION_KINDS,
    ROUTE_STATUSES,
    STOP_STATUSES,
    cost_report,
    exceptions_report,
    get_route,
    list_routes,
    on_time_report,
    route_dict,
    route_row,
    stop_rows,
    temp_report,
)
from frostline.transport_schema import require_transport_schema
from frostline.transport_stops import (
    add_stop,
    arrive_stop,
    fail_stop,
    record_pod,
    remove_stop,
)
from frostline.validation import (
    optional_text,
    require_code,
    require_date,
    require_temp_milli,
    require_text,
)
from frostline.vehiclehold import refuse_if_vehicle_held

__all__ = [
    "EXCEPTION_KINDS",
    "ROUTE_STATUSES",
    "STOP_STATUSES",
    "add_stop",
    "arrive_stop",
    "cancel_route",
    "complete_route",
    "cost_report",
    "create_route",
    "depart_route",
    "exceptions_report",
    "fail_stop",
    "get_route",
    "list_routes",
    "on_time_report",
    "record_pod",
    "record_temp_check",
    "remove_stop",
    "set_costs",
    "temp_report",
]


def create_route(
    conn: sqlite3.Connection,
    *,
    route_date: str,
    vehicle_plate: str,
    driver_name: str,
    planned_depart_at: str | None = None,
    temp_min_milli: int | None = None,
    temp_max_milli: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Plan a delivery route for one vehicle and driver on one date."""
    require_transport_schema(conn)
    day = require_date(route_date, field="route date").isoformat()
    plate = require_code(vehicle_plate, field="vehicle plate")
    driver = require_text(driver_name, field="driver name", max_length=120)
    planned = _planned_moment(planned_depart_at, field="planned departure")
    low = (
        require_temp_milli(temp_min_milli, field="minimum temperature")
        if temp_min_milli is not None
        else None
    )
    high = (
        require_temp_milli(temp_max_milli, field="maximum temperature")
        if temp_max_milli is not None
        else None
    )
    if low is not None and high is not None and low > high:
        raise ValidationError("minimum temperature is above maximum temperature")
    cleaned_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        refuse_if_vehicle_held(conn, plate)
        number = next_document_number(conn, prefix="RTE", table="transport_routes")
        conn.execute(
            "INSERT INTO transport_routes (number, route_date, vehicle_plate, "
            "driver_name, planned_depart_at, temp_min_milli, temp_max_milli, "
            "note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (number, day, plate, driver, planned, low, high, cleaned_note, now_ts()),
        )
        _audit(
            conn,
            actor,
            "route.create",
            number,
            {"route_date": day, "vehicle_plate": plate, "driver_name": driver},
        )
        return route_dict(conn, route_row(conn, number))


def depart_route(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Mark a planned route departed; it must carry at least one stop."""
    require_transport_schema(conn)
    moment = _moment(at, field="departure time")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) != "planned":
            raise StateError(
                f"route {route['number']} is {route['status']}; only a planned route can depart"
            )
        refuse_if_vehicle_held(conn, str(route["vehicle_plate"]))
        if not stop_rows(conn, int(route["id"])):
            raise StateError(f"route {route['number']} has no stops to deliver")
        if moment < _last_event_at(conn, route):
            raise ValidationError("departure time precedes the previous event on the route")
        conn.execute(
            "UPDATE transport_routes SET status = 'in_progress', departed_at = ? WHERE id = ?",
            (moment, int(route["id"])),
        )
        _audit(conn, actor, "route.depart", str(route["number"]), {"departed_at": moment})
        return route_dict(conn, route_row(conn, str(route["number"])))


def record_temp_check(
    conn: sqlite3.Connection,
    *,
    route_number: str,
    temp_milli: int,
    at: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record a manual temperature reading taken on the route."""
    require_transport_schema(conn)
    temp = require_temp_milli(temp_milli)
    cleaned_note = optional_text(note, field="note")
    moment = _moment(at, field="check time")
    with db_module.transaction(conn):
        route = route_row(conn, route_number)
        if str(route["status"]) not in ("planned", "in_progress"):
            raise StateError(
                f"route {route['number']} is {route['status']}; temperature "
                "checks belong to a live route"
            )
        if moment < _last_event_at(conn, route):
            raise ValidationError("check time precedes the previous event on the route")
        conn.execute(
            "INSERT INTO transport_temp_checks (route_id, checked_at, "
            "temp_milli, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(route["id"]), moment, temp, cleaned_note, now_ts()),
        )
        low, high = route["temp_min_milli"], route["temp_max_milli"]
        excursion = (low is not None and temp < int(low)) or (high is not None and temp > int(high))
        _audit(
            conn,
            actor,
            "temp_check",
            str(route["number"]),
            {"checked_at": moment, "temp_milli": temp, "excursion": excursion},
        )
        return temp_report(conn, route_number=str(route["number"]))


# Route closeout is implemented in transport_closeout; re-exported
# here so existing importers keep working unchanged.
from frostline.transport_closeout import cancel_route, complete_route, set_costs  # noqa: E402
