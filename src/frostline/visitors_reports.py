"""Visitor reports: who is on site, who overstayed, who may come in.

All reports judge against an explicit ``as_of`` instant (default:
now) so the gate board can be replayed for an incident review.
Minutes on site and overdue are whole minutes, floored; a visit
exactly at its expected departure is not yet an overstay.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from frostline.chambers_common import Record
from frostline.render import row_to_dict
from frostline.timeutil import minutes_between, now_ts, parse_ts, today_utc
from frostline.validation import (
    capped_limit,
    code_clause,
    require_date,
    require_int_range,
    require_period,
    where_clause,
)
from frostline.visitors_common import VISIT_SELECT, _clean_ts
from frostline.visitors_schema import require_visitors_schema

MAX_HISTORY_DAYS = 366
MAX_EXPIRY_HORIZON_DAYS = 3650


def _as_of(value: str | None) -> str:
    return _clean_ts(value, field="as of") if value is not None else now_ts()


def _visit_entry(row: sqlite3.Row, *, as_of: str) -> Record:
    entry = row_to_dict(row)
    checked_in = str(entry["checked_in_at"])
    if checked_in:
        entry["minutes_on_site"] = max(0, minutes_between(parse_ts(checked_in), parse_ts(as_of)))
    else:
        entry["minutes_on_site"] = None
    return entry


def on_site_report(
    conn: sqlite3.Connection,
    *,
    site_code: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Every visitor currently checked in, longest on site first."""
    require_visitors_schema(conn)
    moment = _as_of(as_of)
    # Replay honesty: a visit checked in after the as-of instant was
    # not on site then, whatever its current status says.
    clauses = ["v.status = 'checked_in'", "v.checked_in_at <= ?"]
    params: list[object] = [moment]
    code_clause(clauses, params, "s.code", site_code, field="site code")
    rows = conn.execute(
        VISIT_SELECT + where_clause(clauses) + " ORDER BY v.checked_in_at, v.id",
        params,
    ).fetchall()
    visits = [_visit_entry(row, as_of=moment) for row in rows]
    return {
        "as_of": moment,
        "site_code": site_code.upper() if site_code else None,
        "on_site_count": len(visits),
        "visits": visits,
    }


def overstay_report(
    conn: sqlite3.Connection,
    *,
    site_code: str | None = None,
    as_of: str | None = None,
    grace_minutes: int = 0,
) -> dict[str, Any]:
    """Checked-in visits past their expected departure, worst first."""
    require_visitors_schema(conn)
    moment = _as_of(as_of)
    grace = require_int_range(grace_minutes, field="grace minutes", minimum=0, maximum=1440)
    clauses = ["v.status = 'checked_in'", "v.checked_in_at <= ?"]
    params: list[object] = [moment]
    code_clause(clauses, params, "s.code", site_code, field="site code")
    rows = conn.execute(
        VISIT_SELECT + where_clause(clauses) + " ORDER BY v.expected_until, v.id",
        params,
    ).fetchall()
    overstays: list[Record] = []
    for row in rows:
        overdue = minutes_between(parse_ts(str(row["expected_until"])), parse_ts(moment))
        if overdue > grace:
            entry = _visit_entry(row, as_of=moment)
            entry["minutes_overdue"] = overdue
            overstays.append(entry)
    overstays.sort(key=lambda entry: -int(entry["minutes_overdue"]))
    return {
        "as_of": moment,
        "site_code": site_code.upper() if site_code else None,
        "grace_minutes": grace,
        "overstay_count": len(overstays),
        "overstays": overstays,
    }


def visit_history(
    conn: sqlite3.Connection,
    *,
    period_start: str,
    period_end: str,
    company_code: str | None = None,
    site_code: str | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Visits expected in a period, with outcome counts.

    Membership is by expected arrival date, so a visit booked for
    the period appears whatever became of it; counts by status say
    how the period actually went.
    """
    require_visitors_schema(conn)
    start, end = require_period(period_start, period_end, max_days=MAX_HISTORY_DAYS)
    clauses = ["date(v.expected_from) BETWEEN ? AND ?"]
    params: list[object] = [start.isoformat(), end.isoformat()]
    code_clause(clauses, params, "c.code", company_code, field="company code")
    code_clause(clauses, params, "s.code", site_code, field="site code")
    rows = conn.execute(
        VISIT_SELECT + where_clause(clauses) + " ORDER BY v.expected_from, v.id LIMIT ?",
        [*params, capped_limit(limit, maximum=5000)],
    ).fetchall()
    # Counts judge the whole period, not just the page returned:
    # a truncated list must not silently understate the outcomes.
    counts = {"expected": 0, "checked_in": 0, "checked_out": 0, "cancelled": 0, "no_show": 0}
    counts_sql = (
        "SELECT v.status AS status, COUNT(*) AS n FROM visits v "  # noqa: S608
        "LEFT JOIN visitor_companies c ON c.id = v.company_id "
        "LEFT JOIN sites s ON s.id = v.site_id " + where_clause(clauses) + " GROUP BY v.status"
    )
    for row in conn.execute(counts_sql, params).fetchall():
        counts[str(row["status"])] = int(row["n"])
    visits: list[Record] = []
    for row in rows:
        entry = row_to_dict(row)
        if entry["checked_in_at"] and entry["checked_out_at"]:
            entry["minutes_on_site"] = minutes_between(
                parse_ts(str(entry["checked_in_at"])), parse_ts(str(entry["checked_out_at"]))
            )
        else:
            entry["minutes_on_site"] = None
        visits.append(entry)
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "visit_count": sum(counts.values()),
        "counts_by_status": counts,
        "visits": visits,
    }


def _company_compliance(row: sqlite3.Row, *, on_date: date, horizon: date) -> Record:
    entry = row_to_dict(row)
    expiry = str(entry["insurance_expiry"])
    reasons: list[str] = []
    warnings: list[str] = []
    if entry["status"] != "approved":
        reasons.append(f"company is {entry['status']}, not approved")
    if entry["kind"] == "contractor" and not expiry:
        reasons.append("no insurance on file")
    if expiry:
        expiry_date = date.fromisoformat(expiry)
        entry["insurance_days_left"] = (expiry_date - on_date).days
        if expiry_date < on_date:
            reasons.append(f"insurance expired on {expiry}")
        elif expiry_date <= horizon:
            warnings.append(f"insurance expires on {expiry}")
    else:
        entry["insurance_days_left"] = None
    entry["can_check_in"] = not reasons
    entry["blocked_reasons"] = reasons
    entry["warnings"] = warnings
    return entry


def compliance_report(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    expiring_within_days: int = 30,
) -> dict[str, Any]:
    """Which companies may send people on site, and which are blocked.

    Judged on the ``as_of`` date with the same rules check-in
    enforces, plus an early warning for insurance expiring within
    the horizon. Blocked companies sort first.
    """
    require_visitors_schema(conn)
    on_date = require_date(as_of, field="as of") if as_of is not None else today_utc()
    horizon_days = require_int_range(
        expiring_within_days,
        field="expiring within days",
        minimum=0,
        maximum=MAX_EXPIRY_HORIZON_DAYS,
    )
    try:
        horizon = on_date + timedelta(days=horizon_days)
    except OverflowError:
        horizon = date.max
    rows = conn.execute("SELECT * FROM visitor_companies ORDER BY code").fetchall()
    companies = [_company_compliance(row, on_date=on_date, horizon=horizon) for row in rows]
    companies.sort(key=lambda entry: (bool(entry["can_check_in"]), str(entry["code"])))
    blocked = [entry for entry in companies if not entry["can_check_in"]]
    expiring = [entry for entry in companies if entry["warnings"] and entry["can_check_in"]]
    return {
        "as_of": on_date.isoformat(),
        "expiring_within_days": horizon_days,
        "company_count": len(companies),
        "blocked_count": len(blocked),
        "expiring_count": len(expiring),
        "companies": companies,
    }
