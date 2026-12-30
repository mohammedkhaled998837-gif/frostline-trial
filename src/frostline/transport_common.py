"""Shared helpers for the transport service modules.

Route lifecycle (:mod:`frostline.transport`) and stop lifecycle
(:mod:`frostline.transport_stops`) share the audit shape, the
timestamp discipline, cost caps, and the route clock; they live
here once so the two halves cannot drift.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import moment_or_now, planned_moment
from frostline.transport_reports import stop_rows
from frostline.validation import require_int_range, require_non_negative_int

Record = dict[str, Any]

# Orders that may be planned onto a route. Drafts are not yet real
# demand and delivered/cancelled orders have nothing to carry.
PLANNABLE_ORDER_STATUSES = ("confirmed", "picking", "packed", "shipped")
MAX_COST_CENTS = 100_000_000_00
MAX_QTY = 10_000_000


_audit = audit.entity_recorder("transport_route", "transport")


# The shared operator-moment guards, under the names this domain uses.
_moment = moment_or_now
_planned_moment = planned_moment


def _cost(value: int | None, *, field: str) -> int:
    if value is None:
        return 0
    cents = require_non_negative_int(value, field=field)
    if cents > MAX_COST_CENTS:
        raise ValidationError(f"{field} is implausibly large, got {cents}")
    return cents


def _last_event_at(conn: sqlite3.Connection, route: sqlite3.Row) -> str:
    row = conn.execute(
        "SELECT MAX(at) AS last FROM ("
        "SELECT arrived_at AS at FROM transport_stops WHERE route_id = ? "
        "UNION ALL SELECT departed_at FROM transport_stops WHERE route_id = ? "
        "UNION ALL SELECT checked_at FROM transport_temp_checks WHERE route_id = ?)",
        (int(route["id"]), int(route["id"]), int(route["id"])),
    ).fetchone()
    last = str(row["last"] or "") if row is not None else ""
    return max(last, str(route["departed_at"]))


def _stop_or_raise(conn: sqlite3.Connection, route: sqlite3.Row, sequence: int) -> sqlite3.Row:
    seq = require_int_range(sequence, field="sequence", minimum=1, maximum=100_000)
    for stop in stop_rows(conn, int(route["id"])):
        if int(stop["sequence"]) == seq:
            return stop
    raise NotFoundError("transport stop", f"{route['number']}#{seq}")


def _resolve_costs(
    route: sqlite3.Row,
    fuel_cents: int | None,
    tolls_cents: int | None,
    driver_cents: int | None,
) -> tuple[int, int, int]:
    """Merge supplied costs over the route's recorded ones, validated."""
    fuel = (
        _cost(fuel_cents, field="fuel cost") if fuel_cents is not None else int(route["fuel_cents"])
    )
    tolls = (
        _cost(tolls_cents, field="tolls cost")
        if tolls_cents is not None
        else int(route["tolls_cents"])
    )
    driver = (
        _cost(driver_cents, field="driver cost")
        if driver_cents is not None
        else int(route["driver_cents"])
    )
    return fuel, tolls, driver
