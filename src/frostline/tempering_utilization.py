"""Tempering period reports: utilization, outcomes, overdue jobs.

Split from :mod:`frostline.tempering_reports` for size; job
presentation and chamber limits stay there, and the names here
are re-exported from there so callers see one reports module.

Utilization counts busy minutes as the overlap of each job's actual
run ``[started_at, finished_at)`` with the report period (a job
still running counts up to the period end), against capacity minutes
of period length times the chamber's concurrent-job limit. All
ratios are exact integer basis points; no float ever appears.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from frostline.errors import ValidationError
from frostline.money import format_money
from frostline.tempering_reports import JOB_SELECT, Record, chamber_job_limit, job_dict
from frostline.tempering_schema import require_tempering_schema
from frostline.timeutil import format_ts, minutes_between, now_ts, parse_date, parse_ts


def _period(period_start: str, period_end: str) -> tuple[str, str, int]:
    """Inclusive date period as ``[start, end)`` timestamps + minutes."""
    start_day = parse_date(period_start, field="period start")
    end_day = parse_date(period_end, field="period end")
    if end_day < start_day:
        raise ValidationError(f"period end {period_end} is before period start {period_start}")
    start = format_ts(parse_ts(start_day.isoformat()))
    try:
        end = format_ts(parse_ts((end_day + timedelta(days=1)).isoformat()))
    except OverflowError:
        raise ValidationError(f"period end {period_end} is beyond representable time") from None
    return start, end, minutes_between(parse_ts(start), parse_ts(end))


def chamber_utilization(
    conn: sqlite3.Connection, *, period_start: str, period_end: str
) -> list[Record]:
    """Busy vs capacity minutes per chamber that ran or holds jobs."""
    require_tempering_schema(conn)
    start, end, period_minutes = _period(period_start, period_end)
    chambers = conn.execute(
        "SELECT DISTINCT c.id, c.code, c.kind FROM chambers c "
        "JOIN tempering_jobs j ON j.chamber_id = c.id ORDER BY c.code"
    ).fetchall()
    report: list[Record] = []
    for chamber in chambers:
        jobs = conn.execute(
            "SELECT status, started_at, finished_at FROM tempering_jobs "
            "WHERE chamber_id = ? AND started_at <> '' AND started_at < ? "
            "AND (finished_at = '' OR finished_at > ?)",
            (chamber["id"], end, start),
        ).fetchall()
        busy = 0
        for job in jobs:
            run_start = max(parse_ts(str(job["started_at"])), parse_ts(start))
            run_end = min(
                parse_ts(str(job["finished_at"])) if job["finished_at"] else parse_ts(end),
                parse_ts(end),
            )
            busy += max(0, minutes_between(run_start, run_end))
        limit = chamber_job_limit(conn, int(chamber["id"]))
        capacity = period_minutes * limit
        counts = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tempering_jobs WHERE chamber_id = ? "
            "AND scheduled_start_at >= ? AND scheduled_start_at < ? GROUP BY status",
            (chamber["id"], start, end),
        ).fetchall()
        by_status = {str(row["status"]): int(row["n"]) for row in counts}
        report.append(
            {
                "chamber_code": chamber["code"],
                "chamber_kind": chamber["kind"],
                "max_concurrent_jobs": limit,
                "busy_minutes": busy,
                "capacity_minutes": capacity,
                "utilization_basis_points": busy * 10_000 // capacity if capacity else 0,
                "jobs_scheduled": sum(by_status.values()),
                "jobs_completed": by_status.get("completed", 0),
                "jobs_failed": by_status.get("failed", 0),
                "jobs_running": by_status.get("running", 0),
            }
        )
    return report


def job_outcomes(conn: sqlite3.Connection, *, period_start: str, period_end: str) -> Record:
    """Finished-job outcomes for a period: counts, rate, charge, units."""
    require_tempering_schema(conn)
    start, end, _ = _period(period_start, period_end)
    rows = conn.execute(
        "SELECT j.kind, j.status, COUNT(*) AS n, "
        "COALESCE(SUM(j.charge_cents), 0) AS charge_cents, "
        "COALESCE(SUM((SELECT SUM(units) FROM tempering_job_lines "
        "WHERE job_id = j.id)), 0) AS units "
        "FROM tempering_jobs j WHERE j.finished_at >= ? AND j.finished_at < ? "
        "GROUP BY j.kind, j.status ORDER BY j.kind, j.status",
        (start, end),
    ).fetchall()
    by_kind: dict[str, Record] = {}
    completed = failed = charge_total = units_total = 0
    for row in rows:
        entry = by_kind.setdefault(
            str(row["kind"]),
            {"kind": row["kind"], "completed": 0, "failed": 0, "charge_cents": 0, "units": 0},
        )
        entry[str(row["status"])] = int(row["n"])
        entry["charge_cents"] += int(row["charge_cents"])
        entry["units"] += int(row["units"])
        charge_total += int(row["charge_cents"])
        units_total += int(row["units"])
        if row["status"] == "completed":
            completed += int(row["n"])
        elif row["status"] == "failed":
            failed += int(row["n"])
    finished = completed + failed
    durations = conn.execute(
        "SELECT started_at, finished_at FROM tempering_jobs "
        "WHERE status = 'completed' AND finished_at >= ? AND finished_at < ?",
        (start, end),
    ).fetchall()
    actual = [
        minutes_between(parse_ts(str(r["started_at"])), parse_ts(str(r["finished_at"])))
        for r in durations
    ]
    return {
        "period_start": period_start,
        "period_end": period_end,
        "completed": completed,
        "failed": failed,
        "completion_basis_points": completed * 10_000 // finished if finished else None,
        "charge_cents": charge_total,
        "charge": format_money(charge_total),
        "units": units_total,
        "average_actual_minutes": sum(actual) // len(actual) if actual else None,
        "by_kind": [by_kind[kind] for kind in sorted(by_kind)],
    }


def overdue_jobs(conn: sqlite3.Connection, *, as_of: str | None = None) -> list[Record]:
    """Running jobs past their scheduled end, most overdue first."""
    require_tempering_schema(conn)
    reference = parse_ts(as_of, field="as of") if as_of else parse_ts(now_ts())
    rows = conn.execute(
        JOB_SELECT + "WHERE j.status = 'running' AND j.scheduled_end_at < ? "
        "ORDER BY j.scheduled_end_at, j.number",
        (format_ts(reference),),
    ).fetchall()
    overdue: list[Record] = []
    for row in rows:
        record = job_dict(conn, row, as_of=format_ts(reference))
        record["minutes_overdue"] = minutes_between(
            parse_ts(str(row["scheduled_end_at"])), reference
        )
        overdue.append(record)
    return overdue
