"""The run ledger for scheduled jobs.

Split from :mod:`frostline.jobs` at the size seam; ``mark_run``
and ``list_runs`` are re-exported there, so callers keep one
import. The rules live with the registry: a run is ledgered once
its moment has arrived (or explicitly as a manual early run), the
schedule advances by whole intervals past the finish so missed
intervals settle in one catch-up, and ledger rows are never
rewritten.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import DatabaseError, StateError, ValidationError
from frostline.jobs import (
    RUN_STATUSES,
    _actor,
    _clean_bool,
    _clean_name,
    _job_row,
    _moment,
    _present,
    _refuse_controls,
)
from frostline.jobs_schema import require_jobs_schema
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import optional_text, require_choice


def mark_run(
    conn: sqlite3.Connection,
    name: str,
    *,
    status: str = "success",
    started_at: str | None = None,
    finished_at: str | None = None,
    duration_seconds: int | None = None,
    manual: bool = False,
    note: str = "",
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Ledger one run and advance the schedule past it.

    Refused while disabled, before the scheduled moment (unless
    ``manual``), and for a window that starts before the job
    existed or before the previous run finished -- the ledger is a
    sequence, not a bag of claims. The result is the ledger row
    plus the job's new ``next_run_at`` and failure streak.
    """
    require_jobs_schema(conn)
    cleaned_name = _clean_name(name)
    cleaned_status = require_choice(status, RUN_STATUSES, field="status")
    cleaned_manual = _clean_bool(manual, field="manual")
    cleaned_note = optional_text(note, field="note", max_length=500)
    _refuse_controls(cleaned_note, field="note")
    cleaned_actor = _actor(actor)
    judged = _moment(at)
    started, finished, duration = _run_window(
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=duration_seconds,
        at=judged,
    )
    if at is not None and finished > judged:
        # An explicitly judged moment cannot ledger a run that
        # finishes after it: that poisons last_run_at and settles
        # intervals nobody has run yet.
        raise ValidationError(
            f"finished_at {format_ts(finished)} is after the judgement moment {format_ts(judged)}"
        )
    with transaction(conn):
        row = _job_row(conn, cleaned_name)
        _present(row)  # corrupt rows fail closed before any judgement
        if not bool(row["enabled"]):
            raise StateError(
                f"scheduled job {cleaned_name!r} is disabled; enable it before marking runs"
            )
        if started < parse_ts(str(row["created_at"])):
            raise ValidationError(
                f"started_at {format_ts(started)} is before the job was created "
                f"at {row['created_at']}"
            )
        if row["last_run_at"] and started < parse_ts(str(row["last_run_at"])):
            raise ValidationError(
                f"started_at {format_ts(started)} is before the previous run "
                f"finished at {row['last_run_at']}"
            )
        scheduled = parse_ts(str(row["next_run_at"]))
        if finished < scheduled and not cleaned_manual:
            raise StateError(
                f"scheduled job {cleaned_name!r} is not due until {row['next_run_at']}; "
                "pass manual=True for an early operator run"
            )
        if cleaned_manual and finished < scheduled:
            try:
                next_run = finished + timedelta(minutes=int(row["interval_minutes"]))
            except OverflowError:
                raise ValidationError("the next run moment runs past the calendar") from None
        else:
            next_run = _advance(scheduled, int(row["interval_minutes"]), finished)
        cursor = conn.execute(
            "INSERT INTO scheduled_job_runs (job_id, status, started_at, finished_at, "
            "duration_seconds, manual, note, ran_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                cleaned_status,
                format_ts(started),
                format_ts(finished),
                duration,
                int(cleaned_manual),
                cleaned_note,
                cleaned_actor,
            ),
        )
        run_id = int(cursor.lastrowid or 0)
        failed = cleaned_status == "failure"
        streak = int(row["consecutive_failures"]) + 1 if failed else 0
        # Without an explicit judgement moment the row stamp follows
        # the run's finish, keeping updated_at on the ledger's own
        # timeline instead of the wall clock of the marking script.
        stamp = judged if at is not None else finished
        conn.execute(
            "UPDATE scheduled_jobs SET next_run_at = ?, last_run_at = ?, "
            "last_status = ?, consecutive_failures = ?, total_runs = total_runs + 1, "
            "total_failures = total_failures + ?, updated_at = ?, updated_by = ? "
            "WHERE id = ?",
            (
                format_ts(next_run),
                format_ts(finished),
                cleaned_status,
                streak,
                int(failed),
                format_ts(stamp),
                cleaned_actor,
                int(row["id"]),
            ),
        )
        audit.record(
            conn,
            actor,
            "job.run",
            "scheduled_job",
            cleaned_name,
            {
                "status": cleaned_status,
                "duration_seconds": duration,
                "manual": cleaned_manual,
                "next_run_at": format_ts(next_run),
            },
        )
        saved = fetch_one(conn, f"{_RUN_SELECT} WHERE r.id = ?", (run_id,))
        if saved is None:
            raise DatabaseError("scheduled job run vanished after insert")
        result = _present_run(saved)
    result["next_run_at"] = format_ts(next_run)
    result["consecutive_failures"] = streak
    return result


# Ledger listing and row presentation live in
# ``jobs_runs_listing`` (split for size); re-exported here so
# callers see one run-ledger module. ``mark_run`` above presents
# its saved row through the same names.
from frostline.jobs_runs_listing import _RUN_SELECT, _present_run  # noqa: E402
from frostline.jobs_runs_listing import list_runs as list_runs  # noqa: E402, PLC0414

# Run-window judging lives in ``jobs_runs_window`` (split for size);
# re-exported here so callers see one run-ledger module.
from frostline.jobs_runs_window import _advance, _run_window, _shift  # noqa: E402,F401
