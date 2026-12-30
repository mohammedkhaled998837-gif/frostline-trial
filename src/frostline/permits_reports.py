"""Permit reports: the live board, expiry alerts, and history.

Expiry is judged against the clock, not a stored status: a live
permit (issued, active, or suspended) whose window has ended is
expired on the board whether or not anyone closed it, because
that is the fact the duty manager needs at handover.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline.chambers_common import Record
from frostline.permits_common import (
    LIVE_STATUSES,
    PERMIT_SELECT,
    _clean_ts,
    _permit_dict,
    _site_chamber_filter,
)
from frostline.permits_schema import require_permits_schema
from frostline.timeutil import format_ts, minutes_between, now_ts, parse_ts
from frostline.validation import (
    capped_limit,
    require_int_range,
    require_period,
)


def _live_rows(
    conn: sqlite3.Connection, *, site_code: str | None, chamber_code: str | None
) -> list[sqlite3.Row]:
    clauses = [f"p.status IN ({', '.join('?' for _ in LIVE_STATUSES)})"]
    params: list[object] = list(LIVE_STATUSES)
    _site_chamber_filter(clauses, params, site_code, chamber_code)
    return conn.execute(
        PERMIT_SELECT + "WHERE " + " AND ".join(clauses) + " ORDER BY p.valid_until, p.id",
        params,
    ).fetchall()


def _board_entry(conn: sqlite3.Connection, row: sqlite3.Row, *, as_of: str) -> Record:
    entry = _permit_dict(conn, row)
    moment = parse_ts(as_of)
    valid_from = parse_ts(str(row["valid_from"]))
    valid_until = parse_ts(str(row["valid_until"]))
    if moment < valid_from:
        entry["window_state"] = "not_yet_valid"
    elif moment >= valid_until:
        entry["window_state"] = "expired"
    else:
        entry["window_state"] = "live"
    entry["minutes_remaining"] = minutes_between(moment, valid_until)
    return entry


def active_board(
    conn: sqlite3.Connection,
    *,
    site_code: str | None = None,
    chamber_code: str | None = None,
    as_of: str | None = None,
) -> Record:
    """Every live permit with its window judged as of a moment.

    Expired-but-unclosed permits stay on the board flagged
    ``expired`` with negative minutes remaining; they are the
    handbacks somebody still owes.
    """
    require_permits_schema(conn)
    moment = _clean_ts(as_of, field="as of") if as_of is not None else now_ts()
    entries = [
        _board_entry(conn, row, as_of=moment)
        for row in _live_rows(conn, site_code=site_code, chamber_code=chamber_code)
    ]
    return {
        "as_of": moment,
        "permits": entries,
        "live_count": sum(1 for e in entries if e["window_state"] == "live"),
        "expired_count": sum(1 for e in entries if e["window_state"] == "expired"),
        "not_yet_valid_count": sum(1 for e in entries if e["window_state"] == "not_yet_valid"),
        "suspended_count": sum(1 for e in entries if e["status"] == "suspended"),
    }


def expiry_alerts(
    conn: sqlite3.Connection,
    *,
    within_hours: int = 4,
    site_code: str | None = None,
    chamber_code: str | None = None,
    as_of: str | None = None,
) -> Record:
    """Live permits already expired or expiring within the horizon.

    Soonest expiry first, so the permit that runs out during this
    shift is read before the one that runs out tomorrow.
    """
    require_permits_schema(conn)
    horizon = require_int_range(within_hours, field="within hours", minimum=0, maximum=24 * 14)
    moment = _clean_ts(as_of, field="as of") if as_of is not None else now_ts()
    try:
        cutoff = format_ts(parse_ts(moment) + timedelta(hours=horizon))
    except OverflowError:
        cutoff = "9999-12-31T23:59:59Z"
    entries = [
        _board_entry(conn, row, as_of=moment)
        for row in _live_rows(conn, site_code=site_code, chamber_code=chamber_code)
        if str(row["valid_until"]) <= cutoff
    ]
    return {
        "as_of": moment,
        "within_hours": horizon,
        "alerts": entries,
        "expired_count": sum(1 for e in entries if e["window_state"] == "expired"),
        "expiring_count": sum(1 for e in entries if e["window_state"] != "expired"),
    }


def permit_history(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
    site_code: str | None = None,
    chamber_code: str | None = None,
    limit: int = 500,
) -> Record:
    """Permits whose validity starts in a period, with outcome counts."""
    require_permits_schema(conn)
    start, end = require_period(period_start, period_end, max_days=366, max_label="permit history")
    clauses = ["date(p.valid_from) BETWEEN ? AND ?"]
    params: list[object] = [start.isoformat(), end.isoformat()]
    _site_chamber_filter(clauses, params, site_code, chamber_code)
    rows = conn.execute(
        PERMIT_SELECT + "WHERE " + " AND ".join(clauses) + " ORDER BY p.valid_from, p.id LIMIT ?",
        [*params, capped_limit(limit, maximum=5000)],
    ).fetchall()
    entries = [_permit_dict(conn, row) for row in rows]
    # Counts and the closed average cover the whole period, not just
    # the returned page: a truncated list must not understate them.
    scoped = conn.execute(
        "SELECT p.status, p.permit_type, p.accepted_at, p.closed_at "
        "FROM permits p LEFT JOIN sites s ON s.id = p.site_id "
        "LEFT JOIN chambers c ON c.id = p.chamber_id "
        "WHERE " + " AND ".join(clauses),
        params,
    ).fetchall()
    closed_durations = [
        minutes_between(parse_ts(str(row["accepted_at"])), parse_ts(str(row["closed_at"])))
        for row in scoped
        if str(row["status"]) == "closed" and str(row["accepted_at"])
    ]
    by_status: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for row in scoped:
        by_status[str(row["status"])] = by_status.get(str(row["status"]), 0) + 1
        by_type[str(row["permit_type"])] = by_type.get(str(row["permit_type"]), 0) + 1
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "permits": entries,
        "by_status": by_status,
        "by_type": by_type,
        "avg_closed_minutes": (
            sum(closed_durations) // len(closed_durations) if closed_durations else None
        ),
    }
