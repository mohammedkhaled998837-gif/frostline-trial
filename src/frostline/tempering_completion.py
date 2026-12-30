"""Tempering job completion and the core-temperature target check.

Split from :mod:`frostline.tempering_lifecycle`, which re-exports
:func:`complete_job` so existing imports keep working. A measured
core temperature that misses the target fails the job and holds its
lots rather than completing; a hit bills started hours.
"""

from __future__ import annotations

import sqlite3

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.tempering_hold import _fail_inside
from frostline.tempering_reports import job_lines, job_row
from frostline.tempering_scheduling import Record, _require_int, _result
from frostline.tempering_schema import require_tempering_schema
from frostline.timeutil import minutes_between, now_ts, parse_ts, require_not_future
from frostline.validation import MAX_STORABLE_INT, format_temp, require_temp_milli


# Full-action form stays for the lifecycle modules; scheduling uses the suffix form.
def _audit(
    conn: sqlite3.Connection, actor: str | None, action: str, number: str, detail: Record
) -> None:
    audit.record(conn, actor, action, "tempering_job", number, detail)


def _target_met(row: sqlite3.Row, achieved_milli: int) -> bool:
    target = int(row["target_core_milli"])
    if row["kind"] == "blast_freeze":
        return achieved_milli <= target
    return abs(achieved_milli - target) <= int(row["tolerance_milli"])


def complete_job(
    conn: sqlite3.Connection,
    number: str,
    *,
    achieved_core_milli: int,
    at: str | None = None,
    actor: str | None = None,
) -> Record:
    """Record completion with the measured core temperature.

    A miss (blast: above target; temper: outside the tolerance band)
    fails the job with the miss as its reason and holds its lots,
    rather than completing. The charge bills started hours.
    """
    require_tempering_schema(conn)
    clean_achieved = require_temp_milli(
        _require_int(achieved_core_milli, field="achieved core temperature"),
        field="achieved core temperature",
    )
    finished = require_not_future(at, field="finished at") if at else now_ts()
    with db_module.transaction(conn):
        row = job_row(conn, number)
        if row["status"] != "running":
            raise StateError(f"job {row['number']} is {row['status']}; only running jobs complete")
        if finished < str(row["started_at"]):
            raise ValidationError("finished at must not be before the start time")
        if not _target_met(row, clean_achieved):
            target = int(row["target_core_milli"])
            if row["kind"] == "blast_freeze":
                reason = (
                    f"core temperature {format_temp(clean_achieved)} did not reach "
                    f"the blast target {format_temp(target)}"
                )
            else:
                reason = (
                    f"core temperature {format_temp(clean_achieved)} is outside the "
                    f"temper band {format_temp(target)} +/- "
                    f"{format_temp(int(row['tolerance_milli']))}"
                )
            _fail_inside(
                conn,
                row,
                reason=reason,
                finished=finished,
                achieved_milli=clean_achieved,
                actor=actor,
            )
        else:
            actual_minutes = minutes_between(parse_ts(str(row["started_at"])), parse_ts(finished))
            billed_hours = max(1, -(-actual_minutes // 60))
            total_units = sum(int(line["units"]) for line in job_lines(conn, int(row["id"])))
            charge = total_units * int(row["rate_cents_per_unit_hour"]) * billed_hours
            if charge > MAX_STORABLE_INT:
                raise ValidationError(
                    "computed charge exceeds storable cents; check the "
                    "rate cents per unit-hour on this job"
                )
            conn.execute(
                "UPDATE tempering_jobs SET status = 'completed', finished_at = ?, "
                "achieved_core_milli = ?, charge_cents = ? WHERE id = ?",
                (finished, clean_achieved, charge, row["id"]),
            )
            _audit(
                conn,
                actor,
                "tempering.complete",
                str(row["number"]),
                {
                    "achieved_core_milli": clean_achieved,
                    "actual_minutes": actual_minutes,
                    "billed_hours": billed_hours,
                    "charge_cents": charge,
                },
            )
    return _result(conn, str(row["number"]))
