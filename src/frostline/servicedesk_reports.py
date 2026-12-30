"""Service desk reports: SLA breaches and response statistics.

Deadlines are elapsed minutes from opening (no business-hour
calendar), and every duration here is whole minutes floored from
the exact timestamps, so a response 30 minutes 59 seconds after
opening counts as 30. Averages are floored the same way; rates are
basis points floored, and an empty population reports ``None``
rather than a flattering zero or a perfect score.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from frostline.chambers_common import Record
from frostline.errors import ValidationError
from frostline.render import row_to_dict
from frostline.servicedesk_common import (
    ACTIVE_STATUSES,
    CATEGORIES,
    PRIORITIES,
    STATUSES,
    TICKET_SELECT,
)
from frostline.servicedesk_schema import require_servicedesk_schema
from frostline.timeutil import now_ts, parse_ts, require_not_future
from frostline.validation import require_period

MAX_PERIOD_DAYS = 366


def _minutes(start: str, end: datetime) -> int:
    return int((end - parse_ts(start)).total_seconds()) // 60


def _breach_row(row: sqlite3.Row, as_of: datetime) -> Record:
    record = row_to_dict(row)
    # Stamps after the as-of moment had not happened yet when the
    # report is judged, however the ticket looks today.
    first_response = str(row["first_response_at"])
    if first_response and parse_ts(first_response) > as_of:
        first_response = ""
    record["response_breached"] = (
        not first_response and parse_ts(str(row["response_due_at"])) < as_of
    ) or (bool(first_response) and parse_ts(first_response) > parse_ts(str(row["response_due_at"])))
    resolved_at = str(row["resolved_at"])
    record["resolution_breached"] = (
        parse_ts(resolved_at) > parse_ts(str(row["resolution_due_at"]))
        if resolved_at
        else parse_ts(str(row["resolution_due_at"])) < as_of
    )
    record["minutes_overdue"] = max(
        0,
        _minutes(str(row["resolution_due_at"]), as_of)
        if not resolved_at
        else _minutes(str(row["resolution_due_at"]), parse_ts(resolved_at)),
    )
    return record


def sla_breach_report(conn: sqlite3.Connection, *, as_of: str | None = None) -> dict[str, object]:
    """Tickets that have missed (or are missing) an SLA deadline.

    Active tickets past their response deadline with no public
    agent reply, and active tickets past their resolution
    deadline, are listed most overdue first; resolved tickets that
    landed late are counted separately so the queue view stays
    about work still owed. ``as_of`` defaults to now and may not
    be in the future.
    """
    require_servicedesk_schema(conn)
    if as_of is not None and (not isinstance(as_of, str) or not as_of.strip()):
        raise ValidationError(f"as of must be a UTC ISO timestamp, got {as_of!r}")
    moment_text = require_not_future(as_of, field="as of") if as_of else now_ts()
    moment = parse_ts(moment_text)
    placeholders = ", ".join("?" for _ in ACTIVE_STATUSES)
    active = conn.execute(
        f"{TICKET_SELECT}WHERE t.status IN ({placeholders}) "
        "AND (((t.first_response_at = '' OR t.first_response_at > ?) "
        "AND t.response_due_at < ?) "
        "OR t.resolution_due_at < ?) "
        "ORDER BY t.resolution_due_at, t.id",
        (*ACTIVE_STATUSES, moment_text, moment_text, moment_text),
    ).fetchall()
    late = conn.execute(
        f"{TICKET_SELECT}WHERE t.status IN ('resolved', 'closed') "
        "AND t.resolved_at <> '' AND t.resolved_at > t.resolution_due_at "
        "ORDER BY t.resolved_at DESC, t.id DESC"
    ).fetchall()
    breaches = [_breach_row(row, moment) for row in active]
    return {
        "as_of": moment_text,
        "breach_count": len(breaches),
        "response_breach_count": sum(1 for row in breaches if row["response_breached"]),
        "resolution_breach_count": sum(1 for row in breaches if row["resolution_breached"]),
        "resolved_late_count": len(late),
        "breaches": breaches,
        "resolved_late": [_breach_row(row, moment) for row in late],
    }


def _rate_bp(part: int, whole: int) -> int | None:
    return None if whole == 0 else part * 10_000 // whole


def _average(total: int, count: int) -> int | None:
    return None if count == 0 else total // count


def servicedesk_stats(
    conn: sqlite3.Connection, *, period_start: str, period_end: str
) -> dict[str, object]:
    """Ticket volumes and SLA attainment for tickets opened in a period.

    First-response and resolution figures cover the tickets that
    have reached those stamps; attainment is measured against each
    ticket's own snapshotted deadline, so a policy change mid
    period never moves the goalposts. CSAT averages are reported
    in hundredths (``450`` means 4.50) to stay exact.
    """
    require_servicedesk_schema(conn)
    start, end = require_period(
        period_start, period_end, max_days=MAX_PERIOD_DAYS, max_label="service desk stats"
    )
    start_text = f"{start.isoformat()}T00:00:00Z"
    # The day after 9999-12-31 does not exist; a lexical bound past
    # every stamp that day keeps the half-open window exact.
    end_text = (
        "9999-12-31T24:00:00Z"
        if end.isoformat() == "9999-12-31"
        else f"{(end + timedelta(days=1)).isoformat()}T00:00:00Z"
    )
    rows = conn.execute(
        f"{TICKET_SELECT}WHERE t.opened_at >= ? AND t.opened_at < ? ORDER BY t.id",
        (start_text, end_text),
    ).fetchall()

    by_status = dict.fromkeys(STATUSES, 0)
    by_priority = dict.fromkeys(PRIORITIES, 0)
    by_category = dict.fromkeys(CATEGORIES, 0)
    response_minutes = response_within = responded = 0
    resolution_minutes = resolution_within = resolved = 0
    reopened = csat_total = csat_count = 0
    for row in rows:
        by_status[str(row["status"])] += 1
        by_priority[str(row["priority"])] += 1
        by_category[str(row["category"])] += 1
        if row["first_response_at"]:
            responded += 1
            response_minutes += _minutes(
                str(row["opened_at"]), parse_ts(str(row["first_response_at"]))
            )
            if parse_ts(str(row["first_response_at"])) <= parse_ts(str(row["response_due_at"])):
                response_within += 1
        if row["resolved_at"]:
            resolved += 1
            resolution_minutes += _minutes(str(row["opened_at"]), parse_ts(str(row["resolved_at"])))
            if parse_ts(str(row["resolved_at"])) <= parse_ts(str(row["resolution_due_at"])):
                resolution_within += 1
        if int(row["reopened_count"]) > 0:
            reopened += 1
        if row["csat_score"] is not None:
            csat_count += 1
            csat_total += int(row["csat_score"])
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "ticket_count": len(rows),
        "by_status": by_status,
        "by_priority": by_priority,
        "by_category": by_category,
        "responded_count": responded,
        "avg_first_response_minutes": _average(response_minutes, responded),
        "first_response_within_sla_bp": _rate_bp(response_within, responded),
        "resolved_count": resolved,
        "avg_resolution_minutes": _average(resolution_minutes, resolved),
        "resolution_within_sla_bp": _rate_bp(resolution_within, resolved),
        "reopened_count": reopened,
        "reopen_rate_bp": _rate_bp(reopened, len(rows)),
        "csat_count": csat_count,
        "csat_avg_hundredths": None if csat_count == 0 else csat_total * 100 // csat_count,
    }
