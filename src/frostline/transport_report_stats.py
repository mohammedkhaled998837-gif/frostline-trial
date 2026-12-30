"""Punctuality, exception, and temperature reports for delivery routes.

Read-only aggregations over the route and stop tables shaped in
:mod:`frostline.transport_reports`. On-time is judged against the
stop's planned arrival plus a grace window; stops without a planned
time are counted separately instead of being silently treated as on
time.
"""

from __future__ import annotations

import sqlite3

from frostline.timeutil import parse_ts
from frostline.transport_reports import (
    EXCEPTION_KINDS,
    Record,
    _period_routes,
    route_row,
    stop_rows,
)
from frostline.transport_schema import require_transport_schema
from frostline.validation import format_temp, require_int_range


def on_time_report(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    grace_minutes: int = 15,
) -> Record:
    """Arrival punctuality against planned stop times plus grace."""
    grace = require_int_range(grace_minutes, field="grace minutes", minimum=0, maximum=1440)
    judged = on_time = late = unplanned = pending = 0
    lateness_total = 0
    worst: Record | None = None
    for row in _period_routes(conn, since, until):
        for stop in stop_rows(conn, int(row["id"])):
            if not str(stop["arrived_at"]):
                pending += 1
                continue
            if not str(stop["planned_at"]):
                unplanned += 1
                continue
            judged += 1
            delta = int(
                (
                    parse_ts(str(stop["arrived_at"])) - parse_ts(str(stop["planned_at"]))
                ).total_seconds()
                // 60
            )
            if delta <= grace:
                on_time += 1
            else:
                late += 1
                lateness_total += delta - grace
                if worst is None or delta > int(worst["late_minutes"]):
                    worst = {
                        "route_number": str(row["number"]),
                        "sequence": int(stop["sequence"]),
                        "order_reference": str(stop["order_reference"]),
                        "planned_at": str(stop["planned_at"]),
                        "arrived_at": str(stop["arrived_at"]),
                        "late_minutes": delta,
                    }
    return {
        "since": since or "",
        "until": until or "",
        "grace_minutes": grace,
        "judged_stops": judged,
        "on_time_stops": on_time,
        "late_stops": late,
        "unplanned_stops": unplanned,
        "pending_stops": pending,
        "on_time_bp": (on_time * 10000 // judged) if judged else None,
        "avg_lateness_minutes": (lateness_total // late) if late else None,
        "worst": worst,
    }


def exceptions_report(
    conn: sqlite3.Connection, *, since: str | None = None, until: str | None = None
) -> Record:
    """Delivery exceptions by kind, with short quantities."""
    by_kind: dict[str, Record] = {}
    rows: list[Record] = []
    for row in _period_routes(conn, since, until):
        for stop in stop_rows(conn, int(row["id"])):
            kind = str(stop["exception_kind"])
            if not kind:
                continue
            received = stop["received_qty"]
            short = (
                max(int(stop["expected_qty"]) - int(received), 0)
                if received is not None
                else int(stop["expected_qty"])
            )
            bucket = by_kind.setdefault(kind, {"kind": kind, "stops": 0, "short_qty": 0})
            bucket["stops"] = int(bucket["stops"]) + 1
            bucket["short_qty"] = int(bucket["short_qty"]) + short
            rows.append(
                {
                    "route_number": str(row["number"]),
                    "route_date": str(row["route_date"]),
                    "sequence": int(stop["sequence"]),
                    "order_reference": str(stop["order_reference"]),
                    "customer_code": str(stop["customer_code"]),
                    "status": str(stop["status"]),
                    "kind": kind,
                    "expected_qty": int(stop["expected_qty"]),
                    "received_qty": received,
                    "short_qty": short,
                    "note": str(stop["exception_note"]),
                }
            )
    return {
        "since": since or "",
        "until": until or "",
        "exception_stops": len(rows),
        "by_kind": [by_kind[kind] for kind in EXCEPTION_KINDS if kind in by_kind],
        "exceptions": rows,
    }


def temp_report(
    conn: sqlite3.Connection,
    *,
    route_number: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> Record:
    """Manual temperature checks with excursion judgement per route band."""
    require_transport_schema(conn)
    if route_number is not None:
        routes = [route_row(conn, route_number)]
    else:
        routes = _period_routes(conn, since, until)
    checks: list[Record] = []
    excursions = 0
    temps: list[int] = []
    for row in routes:
        low, high = row["temp_min_milli"], row["temp_max_milli"]
        for check in conn.execute(
            "SELECT * FROM transport_temp_checks WHERE route_id = ? ORDER BY checked_at, id",
            (int(row["id"]),),
        ):
            temp = int(check["temp_milli"])
            temps.append(temp)
            excursion = (low is not None and temp < int(low)) or (
                high is not None and temp > int(high)
            )
            excursions += 1 if excursion else 0
            checks.append(
                {
                    "route_number": str(row["number"]),
                    "checked_at": str(check["checked_at"]),
                    "temp_milli": temp,
                    "temperature": format_temp(temp),
                    "excursion": excursion,
                    "note": str(check["note"]),
                }
            )
    return {
        "route_number": route_number or "",
        "since": since or "",
        "until": until or "",
        "check_count": len(checks),
        "excursion_count": excursions,
        "min_temp_milli": min(temps) if temps else None,
        "max_temp_milli": max(temps) if temps else None,
        "avg_temp_milli": (sum(temps) // len(temps)) if temps else None,
        "checks": checks,
    }
