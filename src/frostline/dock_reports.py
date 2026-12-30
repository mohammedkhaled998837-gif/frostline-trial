"""Dock appointments: constants, presentation, and reports.

The lifecycle lives in :mod:`frostline.dock`; this module owns the
vocabulary (kinds and statuses), row-to-dict presentation, read-only
listing, and the three operator reports:

- door utilization: booked minutes and actual occupied minutes
  against the minutes in the period, per door;
- carrier punctuality: arrivals judged against the booked window,
  on-time in exact basis points;
- detention totals: minutes held past the booked window end and the
  exact cents they cost, per carrier.

Punctuality rule: an arrival is on time when it lands no earlier
than :data:`ON_TIME_EARLY_MINUTES` before the window opens and no
later than the window end. Early trucks are welcome, but a truck
two hours early is a yard problem, not punctuality, so it counts
separately as early. No-shows count against the carrier in their
own column and are excluded from the on-time denominator, because
a truck that never arrived has no arrival to judge.

Detention rule: minutes the truck stayed past the booked window
end, measured from the actual departure. There is no free grace
beyond the window the carrier booked; the rate is the cents per
minute stored on the appointment at booking time.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline.money import format_money
from frostline.timeutil import minutes_between, parse_ts


def carrier_punctuality(conn: sqlite3.Connection, *, since: str, until: str) -> Record:
    """Arrival punctuality per carrier over appointments in period."""
    _s, _e, _m, rows = _period_appointments(conn, since, until)
    by_carrier: dict[str, Record] = {}
    for row in rows:
        entry = by_carrier.setdefault(
            str(row["carrier_code"]),
            {
                "carrier_code": row["carrier_code"],
                "carrier_name": row["carrier_name"],
                "appointments": 0,
                "arrivals": 0,
                "on_time": 0,
                "early": 0,
                "late": 0,
                "no_shows": 0,
                "cancelled": 0,
                "total_variance_minutes": 0,
            },
        )
        if _count_appointment(entry, row):
            continue
        if not row["arrived_at"]:
            continue
        entry["arrivals"] += 1
        arrived = parse_ts(row["arrived_at"])
        window_start = parse_ts(row["window_start"])
        variance = minutes_between(window_start, arrived)
        entry["total_variance_minutes"] += variance
        # Classify on the real timestamps: truncated minutes would
        # call 15m30s early on-time and 30s past the end on-time.
        if arrived < window_start - timedelta(minutes=ON_TIME_EARLY_MINUTES):
            entry["early"] += 1
        elif arrived > parse_ts(row["window_end"]):
            entry["late"] += 1
        else:
            entry["on_time"] += 1
    result_rows = []
    for entry in by_carrier.values():
        arrivals = int(entry["arrivals"])
        entry["on_time_basis_points"] = (
            int(entry["on_time"]) * 10_000 // arrivals if arrivals else None
        )
        result_rows.append(entry)
    result_rows.sort(key=lambda e: str(e["carrier_code"]))
    return {"since": since, "until": until, "carriers": result_rows}


def detention_totals(conn: sqlite3.Connection, *, since: str, until: str) -> Record:
    """Settled detention minutes and cents per carrier in period."""
    _s, _e, _m, rows = _period_appointments(conn, since, until)
    by_carrier: dict[str, Record] = {}
    for row in rows:
        minutes, cents = detention(row)
        if row["status"] != "completed":
            continue
        entry = by_carrier.setdefault(
            str(row["carrier_code"]),
            {
                "carrier_code": row["carrier_code"],
                "carrier_name": row["carrier_name"],
                "completed": 0,
                "detained": 0,
                "detention_minutes": 0,
                "detention_cents": 0,
            },
        )
        entry["completed"] += 1
        if minutes:
            entry["detained"] += 1
        entry["detention_minutes"] += minutes
        entry["detention_cents"] += cents
    result_rows = []
    for entry in by_carrier.values():
        entry["detention"] = format_money(int(entry["detention_cents"]))
        result_rows.append(entry)
    result_rows.sort(key=lambda e: str(e["carrier_code"]))
    total_cents = sum(int(e["detention_cents"]) for e in result_rows)
    return {
        "since": since,
        "until": until,
        "carriers": result_rows,
        "total_detention_minutes": sum(int(e["detention_minutes"]) for e in result_rows),
        "total_detention_cents": total_cents,
        "total_detention": format_money(total_cents),
    }


# Vocabulary, presentation, and listing live in ``dock_presentation``;
# period window and door utilization live in ``dock_reports_doors``
# (both split for size); re-exported here so callers see one dock module.
from frostline.dock_presentation import (  # noqa: E402
    _APPOINTMENT_SELECT,  # noqa: F401
    _DOOR_SELECT,  # noqa: F401
    APPOINTMENT_KINDS,
    APPOINTMENT_STATUSES,
    CARRIER_STATUSES,
    DOOR_KINDS,
    DOOR_STATUSES,
    HOLDING_STATUSES,
    NO_SHOW_GRACE_MINUTES,
    ON_TIME_EARLY_MINUTES,
    REFERENCE_KINDS,
    Record,
    appointment_dict,
    appointment_row,
    carrier_dict,
    carrier_row,
    detention,
    door_dict,
    door_row,
    list_appointments,
    list_carriers,
    list_doors,
)
from frostline.dock_reports_doors import (  # noqa: E402
    _count_appointment,
    _period_appointments,
    _period_bounds,  # noqa: F401
)
from frostline.dock_reports_doors import (  # noqa: E402
    door_utilization as door_utilization,  # noqa: PLC0414
)

__all__ = [
    "APPOINTMENT_KINDS",
    "APPOINTMENT_STATUSES",
    "CARRIER_STATUSES",
    "DOOR_KINDS",
    "DOOR_STATUSES",
    "HOLDING_STATUSES",
    "NO_SHOW_GRACE_MINUTES",
    "ON_TIME_EARLY_MINUTES",
    "REFERENCE_KINDS",
    "Record",
    "appointment_dict",
    "appointment_row",
    "carrier_dict",
    "carrier_row",
    "detention",
    "door_dict",
    "door_row",
    "list_appointments",
    "list_carriers",
    "list_doors",
]
