"""Tempering job lifecycle: start, complete, fail, and cancel.

Split from :mod:`frostline.tempering`, which keeps scheduling and
re-exports these names so existing imports keep working. A running
job must complete or fail so the product outcome is always
recorded; only a scheduled job can cancel.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline import db as db_module
from frostline.chambers_common import chamber_row
from frostline.errors import (
    CapacityError,
    InsufficientStockError,
    StateError,
    ValidationError,
)
from frostline.tempering_completion import _audit
from frostline.tempering_hold import _fail_inside
from frostline.tempering_reports import (
    EARLY_START_GRACE_MINUTES,
    chamber_job_limit,
    job_lines,
    job_row,
)
from frostline.tempering_scheduling import (
    Record,
    _check_chamber_suits,
    _lot_position,
    _result,
)
from frostline.tempering_schema import require_tempering_schema
from frostline.timeutil import now_ts, parse_ts, require_not_future
from frostline.validation import optional_text, require_text


def start_job(
    conn: sqlite3.Connection, number: str, *, at: str | None = None, actor: str | None = None
) -> Record:
    """Start a scheduled job, enforcing window, capacity, and stock."""
    require_tempering_schema(conn)
    started = require_not_future(at, field="started at") if at else now_ts()
    with db_module.transaction(conn):
        row = job_row(conn, number)
        if row["status"] != "scheduled":
            raise StateError(f"job {row['number']} is {row['status']}; only scheduled jobs start")
        window_opens = parse_ts(str(row["scheduled_start_at"])) - timedelta(
            minutes=EARLY_START_GRACE_MINUTES
        )
        if parse_ts(started) < window_opens:
            raise StateError(
                f"job {row['number']} is scheduled from {row['scheduled_start_at']}; "
                f"it cannot start more than {EARLY_START_GRACE_MINUTES} minutes early"
            )
        chamber = chamber_row(conn, str(row["chamber_code"]))
        _check_chamber_suits(chamber, str(row["kind"]), int(row["target_core_milli"]))
        running = conn.execute(
            "SELECT COUNT(*) AS n FROM tempering_jobs WHERE chamber_id = ? AND status = 'running'",
            (row["chamber_id"],),
        ).fetchone()
        limit = chamber_job_limit(conn, int(row["chamber_id"]))
        if running is not None and int(running["n"]) >= limit:
            raise CapacityError(
                f"chamber {row['chamber_code']} already runs {int(running['n'])} job(s); "
                f"its limit is {limit}"
            )
        for line in job_lines(conn, int(row["id"])):
            lot = _lot_position(conn, int(line["lot_id"]))
            if lot["status"] != "available":
                raise StateError(
                    f"lot {lot['lot_code']} is {lot['status']}; job {row['number']} "
                    "cannot start until it is available again"
                )
            # Units already running in another job are spoken for even
            # if stock dropped after both jobs were scheduled: the
            # same physical units cannot temper in two chambers.
            other_running = conn.execute(
                "SELECT COALESCE(SUM(jl.units), 0) AS units "
                "FROM tempering_job_lines jl "
                "JOIN tempering_jobs j ON j.id = jl.job_id "
                "WHERE jl.lot_id = ? AND j.status = 'running' AND j.id != ?",
                (line["lot_id"], row["id"]),
            ).fetchone()
            free_units = int(lot["available_units"]) - int(other_running["units"])
            if int(line["units"]) > free_units:
                raise InsufficientStockError(
                    f"{lot['sku']} lot {lot['lot_code']}",
                    int(line["units"]),
                    max(0, free_units),
                )
        conn.execute(
            "UPDATE tempering_jobs SET status = 'running', started_at = ? WHERE id = ?",
            (started, row["id"]),
        )
        _audit(conn, actor, "tempering.start", str(row["number"]), {"started_at": started})
    return _result(conn, str(row["number"]))


def fail_job(
    conn: sqlite3.Connection,
    number: str,
    *,
    reason: str,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Fail a running job; its lots go on quality hold."""
    require_tempering_schema(conn)
    clean_reason = require_text(reason, field="failure reason", max_length=2000)
    finished = require_not_future(at, field="finished at") if at else now_ts()
    with db_module.transaction(conn):
        row = job_row(conn, number)
        if row["status"] != "running":
            raise StateError(
                f"job {row['number']} is {row['status']}; only running jobs fail "
                "(cancel a scheduled job instead)"
            )
        if finished < str(row["started_at"]):
            raise ValidationError("finished at must not be before the start time")
        _fail_inside(
            conn, row, reason=clean_reason, finished=finished, achieved_milli=None, actor=actor
        )
    return _result(conn, str(row["number"]))


def cancel_job(
    conn: sqlite3.Connection, number: str, *, reason: str = "", actor: str | None = None
) -> Record:
    """Cancel a scheduled job, releasing its unit commitments."""
    require_tempering_schema(conn)
    clean_reason = optional_text(reason, field="reason", max_length=2000)
    with db_module.transaction(conn):
        row = job_row(conn, number)
        if row["status"] != "scheduled":
            raise StateError(
                f"job {row['number']} is {row['status']}; only scheduled jobs cancel "
                "(complete or fail a running job)"
            )
        conn.execute(
            "UPDATE tempering_jobs SET status = 'cancelled', failure_reason = ? WHERE id = ?",
            (clean_reason, row["id"]),
        )
        _audit(conn, actor, "tempering.cancel", str(row["number"]), {"reason": clean_reason})
    return _result(conn, str(row["number"]))


# Completion lives in tempering_completion (split for size);
# re-exported here so existing imports keep working.
from frostline.tempering_completion import _target_met as _target_met  # noqa: E402, PLC0414
from frostline.tempering_completion import complete_job as complete_job  # noqa: E402, PLC0414
