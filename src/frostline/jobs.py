"""Scheduled jobs registry: intervals, due list, and run ledger.

Frostline does not execute jobs. An operator script (cron, a task
scheduler, a wrapper around the CLI) polls :func:`due_jobs`, runs
each job's ``command_label`` however the site runs things, and
calls :func:`mark_run` with the outcome. That split keeps the
schedule and the evidence in the database while execution stays
where operators already manage it, the same shape report
subscriptions use.

The scheduling rules are deliberately boring:

- A job is due when it is enabled and ``next_run_at`` has arrived.
  The due list is oldest first, so the most overdue job is worked
  first, and each entry says how overdue it is.
- Marking a run ledgers it and advances ``next_run_at`` by whole
  intervals to the first scheduled moment strictly after the run
  finished. A job that was down for a weekend settles every missed
  interval with one catch-up run instead of bursting on recovery.
- A run may only be marked once its moment has arrived, unless it
  is explicitly ``manual`` (an operator running the job early).
  Two pollers racing the same due job therefore cannot both ledger
  it: the second mark finds the next moment already advanced past
  its finish and is refused. A manual run resets the cadence from
  its own finish.
- Disabling skips runs: the due list ignores disabled jobs, and
  re-enabling after the moment passed recomputes the next moment
  one interval out rather than firing immediately.
- Runs are evidence. A run cannot start before the job existed or
  before the previous run finished, its duration must agree with
  its start and finish, and ledger rows are never rewritten.

Every mutation writes an audit entry inside the same transaction
as the change itself, with existence and state checks judged under
the write lock. Timestamps are UTC ISO strings throughout.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline import audit
from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import ConflictError, DatabaseError, NotFoundError, ValidationError
from frostline.jobs_schema import require_jobs_schema
from frostline.timeutil import clean_ts, format_ts, parse_ts, utcnow
from frostline.validation import (
    actor_name,
    optional_text,
    presented_page,
    refuse_hostile_text,
    require_int_range,
    require_pagination,
    require_text,
)

__all__ = [
    "MAX_DURATION_SECONDS",
    "MAX_INTERVAL_MINUTES",
    "RUN_STATUSES",
    "create_job",
    "disable_job",
    "due_jobs",
    "enable_job",
    "get_job",
    "list_jobs",
    "list_runs",
    "mark_run",
    "update_job",
]

RUN_STATUSES: tuple[str, ...] = ("success", "failure")
MAX_INTERVAL_MINUTES = 525600  # one year; longer is a calendar, not an interval
MAX_DURATION_SECONDS = 7 * 24 * 60 * 60  # a week-long run is a stuck run

_JOB_SELECT = (
    "SELECT id, name, command_label, description, interval_minutes, enabled, "
    "next_run_at, last_run_at, last_status, consecutive_failures, total_runs, "
    "total_failures, created_at, created_by, updated_at, updated_by FROM scheduled_jobs"
)


def _moment(value: str | None, *, field: str = "at") -> datetime:
    """An operator moment: ``None`` means now, anything else is judged."""
    if value is None:
        return utcnow()
    return parse_ts(clean_ts(value, field=field), field=field)


def _refuse_controls(text: str, *, field: str) -> None:
    refuse_hostile_text(text, field=field)


def _clean_name(name: str) -> str:
    cleaned = require_text(name, field="name", max_length=120)
    _refuse_controls(cleaned, field="name")
    # Collapse internal spacing so "nightly  backup" cannot evade
    # the unique-name rule against "nightly backup".
    return " ".join(cleaned.split())


def _clean_label(command_label: str) -> str:
    cleaned = require_text(command_label, field="command_label", max_length=200)
    _refuse_controls(cleaned, field="command_label")
    return cleaned


def _clean_description(description: str) -> str:
    cleaned = optional_text(description, field="description", max_length=500)
    _refuse_controls(cleaned, field="description")
    return cleaned


def _actor(actor: str | None) -> str:
    cleaned = actor_name(actor)
    _refuse_controls(cleaned, field="actor")
    return cleaned


def _clean_interval(value: int) -> int:
    return require_int_range(
        value, field="interval_minutes", minimum=1, maximum=MAX_INTERVAL_MINUTES
    )


def _clean_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}")
    return value


def _job_row(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = fetch_one(conn, f"{_JOB_SELECT} WHERE name = ? COLLATE NOCASE", (name,))
    if row is None:
        raise NotFoundError("scheduled job", name)
    return row


def _stored_moment(row: sqlite3.Row, field: str, *, allow_empty: bool = False) -> datetime | None:
    value = row[field]
    if allow_empty and value == "":
        return None
    try:
        parsed = parse_ts(value) if isinstance(value, str) else None
    except ValidationError:
        parsed = None
    if parsed is None or format_ts(parsed) != value:
        raise DatabaseError(f"scheduled job row {row['id']} is incoherent; refusing to judge it")
    return parsed


def _present(row: sqlite3.Row) -> dict[str, Any]:
    """A job row as a dict, judged fail-closed when corrupt.

    A hand-edited or half-restored row must surface typed instead
    of presenting truncated values or silently never coming due.
    """
    counters = (row["consecutive_failures"], row["total_runs"], row["total_failures"])
    if (
        not isinstance(row["interval_minutes"], int)
        or isinstance(row["interval_minutes"], bool)
        or not 1 <= int(row["interval_minutes"]) <= MAX_INTERVAL_MINUTES
        or row["enabled"] not in (0, 1)
        or not all(isinstance(count, int) and count >= 0 for count in counters)
        or int(row["total_failures"]) > int(row["total_runs"])
        or int(row["consecutive_failures"]) > int(row["total_failures"])
        or row["last_status"] not in ("", *RUN_STATUSES)
        or (row["last_run_at"] == "") != (row["last_status"] == "")
        or (row["total_runs"] == 0) != (row["last_run_at"] == "")
        or not isinstance(row["name"], str)
        or not row["name"]
        or not isinstance(row["command_label"], str)
        or not row["command_label"]
    ):
        raise DatabaseError(f"scheduled job row {row['id']} is incoherent; refusing to judge it")
    _stored_moment(row, "next_run_at")
    _stored_moment(row, "created_at")
    _stored_moment(row, "updated_at")
    _stored_moment(row, "last_run_at", allow_empty=True)
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "command_label": str(row["command_label"]),
        "description": str(row["description"]),
        "interval_minutes": int(row["interval_minutes"]),
        "enabled": bool(row["enabled"]),
        "next_run_at": str(row["next_run_at"]),
        "last_run_at": str(row["last_run_at"]),
        "last_status": str(row["last_status"]),
        "consecutive_failures": int(row["consecutive_failures"]),
        "total_runs": int(row["total_runs"]),
        "total_failures": int(row["total_failures"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def create_job(
    conn: sqlite3.Connection,
    name: str,
    *,
    command_label: str,
    interval_minutes: int,
    description: str = "",
    enabled: bool = True,
    start_at: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a job; first run one interval out unless staged.

    ``start_at`` stages the first due moment explicitly (in the
    past means due immediately, for a job being adopted mid-flight).
    Names are unique case-insensitively and never recycled: there
    is no delete, disabling is how a job retires, so its ledger
    stays answerable.
    """
    require_jobs_schema(conn)
    cleaned_name = _clean_name(name)
    cleaned_label = _clean_label(command_label)
    cleaned_interval = _clean_interval(interval_minutes)
    cleaned_description = _clean_description(description)
    cleaned_enabled = _clean_bool(enabled, field="enabled")
    created = _moment(at)
    if start_at is None:
        try:
            next_run = created + timedelta(minutes=cleaned_interval)
        except OverflowError:
            raise ValidationError("the next run moment runs past the calendar") from None
    else:
        next_run = _moment(start_at, field="start_at")
    with transaction(conn):
        clash = fetch_one(
            conn, "SELECT id FROM scheduled_jobs WHERE name = ? COLLATE NOCASE", (cleaned_name,)
        )
        if clash is not None:
            raise ConflictError(f"a scheduled job named {cleaned_name!r} already exists")
        conn.execute(
            "INSERT INTO scheduled_jobs (name, command_label, description, "
            "interval_minutes, enabled, next_run_at, created_at, created_by, "
            "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned_name,
                cleaned_label,
                cleaned_description,
                cleaned_interval,
                int(cleaned_enabled),
                format_ts(next_run),
                format_ts(created),
                _actor(actor),
                format_ts(created),
                _actor(actor),
            ),
        )
        audit.record(
            conn,
            actor,
            "job.created",
            "scheduled_job",
            cleaned_name,
            {
                "command_label": cleaned_label,
                "interval_minutes": cleaned_interval,
                "enabled": cleaned_enabled,
                "next_run_at": format_ts(next_run),
            },
        )
        row = _job_row(conn, cleaned_name)
    return _present(row)


def get_job(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    """One job by name, case-insensitively."""
    require_jobs_schema(conn)
    return _present(_job_row(conn, _clean_name(name)))


def list_jobs(
    conn: sqlite3.Connection,
    *,
    enabled: bool | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Jobs by name, optionally only enabled or only disabled ones."""
    require_jobs_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if enabled is not None:
        clauses.append("enabled = ?")
        params.append(int(_clean_bool(enabled, field="enabled")))
    return presented_page(
        conn,
        _JOB_SELECT,
        clauses,
        params,
        order_by="name COLLATE NOCASE",
        limit=limit,
        offset=offset,
        present=_present,
    )


def update_job(
    conn: sqlite3.Connection,
    name: str,
    *,
    command_label: str | None = None,
    interval_minutes: int | None = None,
    description: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Change a job's label, interval, or description.

    Only fields actually passed change; an update that changes
    nothing writes no audit entry. Changing the interval rephases
    the schedule from the last run (or from now, if it has never
    run), so the next moment is one new interval after that anchor
    rather than a leftover of the old cadence. The result carries
    ``changed``: the field names that moved.
    """
    require_jobs_schema(conn)
    cleaned_name = _clean_name(name)
    judged = _moment(at)
    with transaction(conn):
        row = _job_row(conn, cleaned_name)
        current = _present(row)
        if judged < parse_ts(current["created_at"]):
            raise ValidationError(
                f"at {format_ts(judged)} is before the job was created at {current['created_at']}"
            )
        wanted: dict[str, Any] = {}
        if command_label is not None:
            wanted["command_label"] = _clean_label(command_label)
        if interval_minutes is not None:
            wanted["interval_minutes"] = _clean_interval(interval_minutes)
        if description is not None:
            wanted["description"] = _clean_description(description)
        changed = {field: value for field, value in wanted.items() if current[field] != value}
        if changed:
            assignments = ", ".join(f"{field} = ?" for field in changed)
            values: list[object] = list(changed.values())
            if "interval_minutes" in changed:
                anchor = parse_ts(current["last_run_at"]) if current["last_run_at"] else judged
                try:
                    next_run = anchor + timedelta(minutes=int(changed["interval_minutes"]))
                except OverflowError:
                    raise ValidationError("the next run moment runs past the calendar") from None
                assignments += ", next_run_at = ?"
                values.append(format_ts(next_run))
            # Field names come from the fixed wanted set above, never input.
            conn.execute(
                f"UPDATE scheduled_jobs SET {assignments}, updated_at = ?, updated_by = ? "  # noqa: S608
                "WHERE id = ?",
                (*values, format_ts(judged), _actor(actor), int(row["id"])),
            )
            audit.record(
                conn,
                actor,
                "job.updated",
                "scheduled_job",
                cleaned_name,
                {field: {"from": current[field], "to": value} for field, value in changed.items()},
            )
            row = _job_row(conn, cleaned_name)
    result = _present(row)
    result["changed"] = sorted(changed)
    return result


def _set_enabled(
    conn: sqlite3.Connection,
    name: str,
    *,
    enabled: bool,
    at: str | None,
    actor: str | None,
) -> dict[str, Any]:
    require_jobs_schema(conn)
    cleaned_name = _clean_name(name)
    judged = _moment(at)
    with transaction(conn):
        row = _job_row(conn, cleaned_name)
        current = _present(row)
        # A backdated toggle would rewind updated_at and, on enable,
        # recompute the next moment into the past -- defeating the
        # skip-missed-runs rule. Chronology is judged first.
        if judged < parse_ts(current["created_at"]) or judged < parse_ts(current["updated_at"]):
            raise ValidationError(
                f"at {format_ts(judged)} is before the job's last change at {current['updated_at']}"
            )
        if bool(row["enabled"]) == enabled:
            return current  # idempotent: no stamp, no audit entry
        next_run = parse_ts(str(row["next_run_at"]))
        if enabled and next_run <= judged:
            # Runs that fell due while disabled are skipped, not
            # caught up: the next moment is one interval out.
            try:
                next_run = judged + timedelta(minutes=int(row["interval_minutes"]))
            except OverflowError:
                raise ValidationError("the next run moment runs past the calendar") from None
        conn.execute(
            "UPDATE scheduled_jobs SET enabled = ?, next_run_at = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (
                int(enabled),
                format_ts(next_run),
                format_ts(judged),
                _actor(actor),
                int(row["id"]),
            ),
        )
        audit.record(
            conn,
            actor,
            "job.enabled" if enabled else "job.disabled",
            "scheduled_job",
            cleaned_name,
            {"next_run_at": format_ts(next_run)},
        )
        row = _job_row(conn, cleaned_name)
    return _present(row)


def enable_job(
    conn: sqlite3.Connection,
    name: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Enable a job, skipping moments that passed while disabled."""
    return _set_enabled(conn, name, enabled=True, at=at, actor=actor)


def disable_job(
    conn: sqlite3.Connection,
    name: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Disable a job; the schedule and ledger stay. Idempotent."""
    return _set_enabled(conn, name, enabled=False, at=at, actor=actor)


def due_jobs(
    conn: sqlite3.Connection,
    *,
    at: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Enabled jobs whose moment has arrived, most overdue first.

    Each entry carries ``overdue_seconds`` (0 when due exactly now)
    and ``missed_intervals``: how many whole intervals have passed
    since the scheduled moment, so a poller can tell a job that is
    a minute late from one that has been down all weekend. One
    marked run settles them all either way.
    """
    require_jobs_schema(conn)
    require_pagination(limit, 0)
    judged = _moment(at)
    # Every enabled row is judged before filtering: a corrupt
    # next_run_at must fail closed, not silently never come due
    # because it sorts after every real timestamp.
    rows = fetch_all(
        conn,
        f"{_JOB_SELECT} WHERE enabled = 1 ORDER BY next_run_at, name COLLATE NOCASE",
    )
    entries = [_present(row) for row in rows]
    due: list[dict[str, Any]] = []
    for entry in entries:
        overdue = int((judged - parse_ts(entry["next_run_at"])).total_seconds())
        if overdue < 0:
            continue
        entry["overdue_seconds"] = overdue
        entry["missed_intervals"] = overdue // (entry["interval_minutes"] * 60)
        due.append(entry)
        if len(due) >= limit:
            break
    return due


# The run ledger lives in jobs_runs (size seam); re-exported so
# callers keep one import, the retention_sweep precedent.
from frostline.jobs_runs import list_runs, mark_run  # noqa: E402
