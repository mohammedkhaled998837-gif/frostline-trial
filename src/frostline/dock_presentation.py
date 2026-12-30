"""Dock appointments: vocabulary, presentation, and listing.

Split from :mod:`frostline.dock_reports` at the presentation seam:
the kinds and statuses, the row lookups, the row-to-dict shapes,
and the read-only listing live here; the operator reports live
there. ``dock_reports`` re-exports these names so existing callers
keep one import path.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.dock_schema import require_dock_schema
from frostline.errors import NotFoundError
from frostline.money import format_money
from frostline.timeutil import minutes_between, parse_date, parse_ts
from frostline.validation import (
    capped_limit,
    code_clause,
    require_code,
    status_filter,
    where_suffix,
)

Record = dict[str, Any]

DOOR_KINDS: tuple[str, ...] = ("inbound", "outbound", "both")
DOOR_STATUSES: tuple[str, ...] = ("active", "maintenance", "retired")
CARRIER_STATUSES: tuple[str, ...] = ("active", "suspended", "closed")
APPOINTMENT_KINDS: tuple[str, ...] = ("receive", "ship")
APPOINTMENT_STATUSES: tuple[str, ...] = (
    "booked",
    "checked_in",
    "loading",
    "completed",
    "no_show",
    "cancelled",
)
# Statuses that still hold the door against overlapping bookings.
HOLDING_STATUSES: tuple[str, ...] = ("booked", "checked_in", "loading")
REFERENCE_KINDS: tuple[str, ...] = ("receipt", "order")

# A booked truck that has not checked in this many minutes after its
# window ends may be marked no-show; before that the carrier still
# has the benefit of traffic.
NO_SHOW_GRACE_MINUTES = 30
# Arrivals this many minutes before the window opens still count as
# on time; earlier than that is reported as early.
ON_TIME_EARLY_MINUTES = 15

_DOOR_SELECT = (
    "SELECT d.*, s.code AS site_code, s.status AS site_status "
    "FROM dock_doors d LEFT JOIN sites s ON s.id = d.site_id"
)
_APPOINTMENT_SELECT = (
    "SELECT a.*, d.code AS door_code, d.kind AS door_kind, "
    "c.code AS carrier_code, c.name AS carrier_name "
    "FROM dock_appointments a "
    "JOIN dock_doors d ON d.id = a.door_id "
    "JOIN dock_carriers c ON c.id = a.carrier_id"
)


def door_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    cleaned = require_code(code, field="door code")
    row = conn.execute(_DOOR_SELECT + " WHERE d.code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("dock door", cleaned)
    return row  # type: ignore[no-any-return]


def carrier_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    cleaned = require_code(code, field="carrier code")
    row = conn.execute("SELECT * FROM dock_carriers WHERE code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("carrier", cleaned)
    return row  # type: ignore[no-any-return]


def appointment_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    cleaned = number.strip().upper()
    row = conn.execute(_APPOINTMENT_SELECT + " WHERE a.number = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("dock appointment", cleaned)
    return row  # type: ignore[no-any-return]


def door_dict(row: sqlite3.Row) -> Record:
    return {
        "code": row["code"],
        "name": row["name"],
        "site_code": row["site_code"] or "",
        "kind": row["kind"],
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "retired_at": row["retired_at"],
    }


def carrier_dict(row: sqlite3.Row) -> Record:
    return {
        "code": row["code"],
        "name": row["name"],
        "contact_name": row["contact_name"],
        "contact_email": row["contact_email"],
        "contact_phone": row["contact_phone"],
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "closed_at": row["closed_at"],
    }


def detention(row: sqlite3.Row) -> tuple[int, int]:
    """(detention minutes, detention cents) for one appointment row.

    Only a departed truck can owe detention; a truck still on the
    door reports zero here and its running exposure is the operator's
    clock, not a settled charge.
    """
    if not row["departed_at"]:
        return 0, 0
    # Any started minute past the window is a detained minute:
    # departing 30 seconds late is not free detention.
    seconds = int((parse_ts(row["departed_at"]) - parse_ts(row["window_end"])).total_seconds())
    minutes = -(-seconds // 60) if seconds > 0 else 0
    return minutes, minutes * int(row["detention_rate_cents_per_minute"])


def appointment_dict(row: sqlite3.Row) -> Record:
    variance: int | None = None
    if row["arrived_at"]:
        variance = minutes_between(parse_ts(row["window_start"]), parse_ts(row["arrived_at"]))
    minutes, cents = detention(row)
    return {
        "number": row["number"],
        "door_code": row["door_code"],
        "carrier_code": row["carrier_code"],
        "carrier_name": row["carrier_name"],
        "kind": row["kind"],
        "status": row["status"],
        "window_start": row["window_start"],
        "window_end": row["window_end"],
        "window_minutes": minutes_between(
            parse_ts(row["window_start"]), parse_ts(row["window_end"])
        ),
        "reference_kind": row["reference_kind"],
        "reference_code": row["reference_code"],
        "detention_rate_cents_per_minute": int(row["detention_rate_cents_per_minute"]),
        "arrived_at": row["arrived_at"],
        "arrival_variance_minutes": variance,
        "loading_started_at": row["loading_started_at"],
        "departed_at": row["departed_at"],
        "detention_minutes": minutes,
        "detention_cents": cents,
        "detention": format_money(cents),
        "closed_at": row["closed_at"],
        "note": row["note"],
        "created_at": row["created_at"],
    }


def list_doors(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 200
) -> list[Record]:
    require_dock_schema(conn)
    capped = capped_limit(limit)
    clauses, params = status_filter(status, DOOR_STATUSES, field="door status", column="d.status")
    params.append(capped)
    rows = conn.execute(
        _DOOR_SELECT + where_suffix(clauses) + " ORDER BY d.code LIMIT ?", params
    ).fetchall()
    return [door_dict(row) for row in rows]


def list_carriers(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 200
) -> list[Record]:
    require_dock_schema(conn)
    capped = capped_limit(limit)
    clauses, params = status_filter(status, CARRIER_STATUSES, field="carrier status")
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM dock_carriers{where_suffix(clauses)} ORDER BY code LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [carrier_dict(row) for row in rows]


def list_appointments(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    door_code: str | None = None,
    carrier_code: str | None = None,
    on_date: str | None = None,
    limit: int = 200,
) -> list[Record]:
    """Appointments in window order, optionally for one UTC date."""
    require_dock_schema(conn)
    capped = capped_limit(limit)
    clauses, params = status_filter(
        status, APPOINTMENT_STATUSES, field="appointment status", column="a.status"
    )
    code_clause(clauses, params, "d.code", door_code, field="door code")
    code_clause(clauses, params, "c.code", carrier_code, field="carrier code")
    if on_date is not None:
        day = parse_date(on_date, field="date")
        clauses.append("a.window_start >= ? AND a.window_start < ?")
        params.append(f"{day.isoformat()}T00:00:00Z")
        # The day after 9999-12-31 is unrepresentable; a lexical bound
        # past every storable timestamp keeps the half-open range.
        params.append(
            "9999-12-32T00:00:00Z"
            if day == date.max
            else f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"
        )
    params.append(capped)
    rows = conn.execute(
        _APPOINTMENT_SELECT + where_suffix(clauses) + " ORDER BY a.window_start, a.number LIMIT ?",
        params,
    ).fetchall()
    return [appointment_dict(row) for row in rows]
