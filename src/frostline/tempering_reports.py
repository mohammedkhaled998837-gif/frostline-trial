"""Tempering read models and reports.

Job presentation (row lookup, lines, record shaping), the shared
job constants, and chamber-limit reference data. The period
reports -- chamber utilization, job outcomes, and overdue running
jobs -- live in :mod:`frostline.tempering_utilization` (split for
size) and are re-exported here. Scheduling and lifecycle
transitions live in :mod:`frostline.tempering`, which imports the
presentation helpers from here so a job record looks the same
wherever it is returned.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import chamber_filter, chamber_row
from frostline.errors import NotFoundError, StateError
from frostline.money import format_money
from frostline.render import row_to_dict
from frostline.tempering_schema import require_tempering_schema
from frostline.timeutil import minutes_between, now_ts, parse_ts
from frostline.validation import (
    actor_name,
    format_temp,
    require_choice,
    require_code,
    require_positive_int,
    where_clause,
)

Record = dict[str, Any]

JOB_KINDS = ("blast_freeze", "temper")
JOB_STATUSES = ("scheduled", "running", "completed", "failed", "cancelled")
OPEN_JOB_STATUSES = ("scheduled", "running")

# Which chamber kinds may run which job kind. A freezer holds product
# already frozen; it neither blast-freezes nor tempers.
KIND_CHAMBERS: dict[str, tuple[str, ...]] = {
    "blast_freeze": ("blast",),
    "temper": ("chiller", "ambient"),
}

DEFAULT_MAX_CONCURRENT_JOBS = 1
DEFAULT_TOLERANCE_MILLI = 2_000
# A job may start up to this long before its scheduled window opens.
EARLY_START_GRACE_MINUTES = 30

JOB_SELECT = (
    "SELECT j.*, c.code AS chamber_code, c.kind AS chamber_kind, "
    "cu.code AS customer_code FROM tempering_jobs j "
    "JOIN chambers c ON c.id = j.chamber_id "
    "JOIN customers cu ON cu.id = j.customer_id "
)


def job_row(conn: sqlite3.Connection, number: str) -> sqlite3.Row:
    normalized = require_code(number, field="job number")
    row = conn.execute(JOB_SELECT + "WHERE j.number = ?", (normalized,)).fetchone()
    if row is None:
        raise NotFoundError("tempering job", normalized)
    return row  # type: ignore[no-any-return]


def job_lines(conn: sqlite3.Connection, job_id: int) -> list[Record]:
    rows = conn.execute(
        "SELECT jl.id, jl.lot_id, jl.units, jl.quality_hold, jl.lot_quarantined, "
        "l.lot_code, l.status AS lot_status, p.sku FROM tempering_job_lines jl "
        "JOIN lots l ON l.id = jl.lot_id JOIN products p ON p.id = l.product_id "
        "WHERE jl.job_id = ? ORDER BY jl.id",
        (job_id,),
    ).fetchall()
    lines: list[Record] = []
    for row in rows:
        line = row_to_dict(row)
        line["quality_hold"] = bool(row["quality_hold"])
        line["lot_quarantined"] = bool(row["lot_quarantined"])
        lines.append(line)
    return lines


def job_dict(conn: sqlite3.Connection, row: sqlite3.Row, *, as_of: str | None = None) -> Record:
    record = row_to_dict(row)
    record["target_core"] = format_temp(int(row["target_core_milli"]))
    record["achieved_core"] = (
        format_temp(int(row["achieved_core_milli"]))
        if row["achieved_core_milli"] is not None
        else None
    )
    record["charge"] = (
        format_money(int(row["charge_cents"])) if row["charge_cents"] is not None else None
    )
    lines = job_lines(conn, int(row["id"]))
    record["lines"] = lines
    record["total_units"] = sum(int(line["units"]) for line in lines)
    record["quality_hold"] = any(line["quality_hold"] for line in lines)
    record["actual_minutes"] = (
        minutes_between(parse_ts(str(row["started_at"])), parse_ts(str(row["finished_at"])))
        if row["started_at"] and row["finished_at"]
        else None
    )
    reference = parse_ts(as_of, field="as of") if as_of else parse_ts(now_ts())
    record["overdue"] = bool(
        row["status"] == "running" and parse_ts(str(row["scheduled_end_at"])) < reference
    )
    return record


def get_job(conn: sqlite3.Connection, number: str, *, as_of: str | None = None) -> Record:
    require_tempering_schema(conn)
    return job_dict(conn, job_row(conn, number), as_of=as_of)


def list_jobs(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    kind: str | None = None,
    chamber_code: str | None = None,
    customer_code: str | None = None,
    open_only: bool = False,
    limit: int = 100,
) -> list[Record]:
    require_tempering_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if open_only:
        clauses.append("j.status IN ('scheduled', 'running')")
    elif status is not None:
        clauses.append("j.status = ?")
        params.append(require_choice(status, JOB_STATUSES, field="job status"))
    if kind is not None:
        clauses.append("j.kind = ?")
        params.append(require_choice(kind, JOB_KINDS, field="job kind"))
    chamber_filter(conn, clauses, params, chamber_code, column="j.chamber_id")
    if customer_code is not None:
        clauses.append("cu.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    where = where_clause(clauses)
    rows = conn.execute(
        JOB_SELECT + where + " ORDER BY j.scheduled_start_at, j.number LIMIT ?",
        [*params, require_positive_int(limit, field="limit")],
    ).fetchall()
    return [job_dict(conn, row) for row in rows]


def chamber_job_limit(conn: sqlite3.Connection, chamber_id: int) -> int:
    row = conn.execute(
        "SELECT max_concurrent_jobs FROM tempering_chamber_limits WHERE chamber_id = ?",
        (chamber_id,),
    ).fetchone()
    return int(row["max_concurrent_jobs"]) if row is not None else DEFAULT_MAX_CONCURRENT_JOBS


def chamber_limit(conn: sqlite3.Connection, chamber_code: str) -> Record:
    """The concurrent-job limit for a chamber, configured or default."""
    require_tempering_schema(conn)
    chamber = chamber_row(conn, chamber_code)
    configured = conn.execute(
        "SELECT 1 FROM tempering_chamber_limits WHERE chamber_id = ?", (chamber["id"],)
    ).fetchone()
    running = conn.execute(
        "SELECT COUNT(*) AS n FROM tempering_jobs WHERE chamber_id = ? AND status = 'running'",
        (chamber["id"],),
    ).fetchone()
    return {
        "chamber_code": chamber["code"],
        "chamber_kind": chamber["kind"],
        "max_concurrent_jobs": chamber_job_limit(conn, int(chamber["id"])),
        "configured": configured is not None,
        "running_jobs": int(running["n"]) if running is not None else 0,
    }


def set_chamber_limit(
    conn: sqlite3.Connection,
    chamber_code: str,
    *,
    max_concurrent_jobs: int,
    actor: str | None = None,
) -> Record:
    """Set a chamber's concurrent running-job limit."""
    require_tempering_schema(conn)
    clean_max = require_positive_int(max_concurrent_jobs, field="max concurrent jobs")
    with db_module.transaction(conn):
        chamber = chamber_row(conn, chamber_code)
        if chamber["status"] == "decommissioned":
            raise StateError(f"chamber {chamber['code']} is decommissioned")
        conn.execute(
            "INSERT INTO tempering_chamber_limits "
            "(chamber_id, max_concurrent_jobs, updated_by, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(chamber_id) DO UPDATE SET "
            "max_concurrent_jobs = excluded.max_concurrent_jobs, "
            "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
            (chamber["id"], clean_max, actor_name(actor), now_ts()),
        )
        audit.record(
            conn,
            actor=actor,
            action="tempering.limit.set",
            entity="chamber",
            entity_id=str(chamber["code"]),
            detail={"max_concurrent_jobs": clean_max},
        )
    return chamber_limit(conn, str(chamber["code"]))


# Period reports live in ``tempering_utilization`` (split for
# size); re-exported here so callers see one reports module.
from frostline.tempering_utilization import _period as _period  # noqa: E402, PLC0414
from frostline.tempering_utilization import chamber_utilization as chamber_utilization  # noqa: E402, PLC0414
from frostline.tempering_utilization import job_outcomes as job_outcomes  # noqa: E402, PLC0414
from frostline.tempering_utilization import overdue_jobs as overdue_jobs  # noqa: E402, PLC0414
