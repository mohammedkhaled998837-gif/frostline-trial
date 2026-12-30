"""Schema for the scheduled jobs registry.

The DDL is not wired into the numbered migrations yet; the builder
adds :data:`JOBS_DDL` to the append-only ``_DDL`` tuple in
``db_migrations.py`` (position in the tuple is the version)::

    from frostline.jobs_schema import JOBS_DDL

    _DDL = (..., JOBS_DDL)

Until that lands, :func:`apply_jobs_schema` creates the tables
directly (that is how the tests build their databases), and service
entry points call :func:`require_jobs_schema` so an older database
fails with a typed error instead of a raw sqlite message.

Only new tables and their indexes are created; nothing existing is
altered, and no foreign key points outside the pair.

Model notes:

- A job is a named piece of recurring operator work (``nightly
  backup``, ``expiry sweep``) with a fixed interval in minutes and
  a ``command_label`` naming what the operator's script runs.
  Frostline never executes the label itself: an external scheduler
  polls the due list, runs the work, and marks the run, the same
  split report subscriptions and webhook dispatch already use. The
  registry is the schedule and the evidence, not the executor.
- ``next_run_at`` is maintained on the row: set at creation,
  advanced by each marked run past every interval the run
  settled, and recomputed when a disabled job is re-enabled after
  its moment passed, so a pause skips runs instead of bursting
  them on resume.
- Every marked run appends a ``scheduled_job_runs`` row (status,
  start and finish, duration, note) that is never updated or
  deleted by the service, so "did the backup run last night, and
  how long did it take" is answerable from the database alone.
  ``last_run_at``/``last_status``/the counters on the job row are
  the at-a-glance summary of that ledger.

Timestamps are stored UTC ISO strings; an empty ``last_run_at`` or
``last_status`` means the job has never run.
"""

from __future__ import annotations

from frostline.schema_common import schema_functions

JOBS_DDL = """
CREATE TABLE scheduled_jobs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    command_label TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    interval_minutes INTEGER NOT NULL
        CHECK (interval_minutes BETWEEN 1 AND 525600),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    next_run_at TEXT NOT NULL,
    last_run_at TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT ''
        CHECK (last_status IN ('', 'success', 'failure')),
    consecutive_failures INTEGER NOT NULL DEFAULT 0
        CHECK (consecutive_failures >= 0),
    total_runs INTEGER NOT NULL DEFAULT 0 CHECK (total_runs >= 0),
    total_failures INTEGER NOT NULL DEFAULT 0 CHECK (total_failures >= 0),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    CHECK (name <> ''),
    CHECK (command_label <> ''),
    CHECK (total_failures <= total_runs),
    CHECK (consecutive_failures <= total_failures)
);
CREATE UNIQUE INDEX idx_scheduled_jobs_name
    ON scheduled_jobs(name COLLATE NOCASE);
CREATE INDEX idx_scheduled_jobs_due
    ON scheduled_jobs(enabled, next_run_at);
CREATE TABLE scheduled_job_runs (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES scheduled_jobs(id),
    status TEXT NOT NULL CHECK (status IN ('success', 'failure')),
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL CHECK (duration_seconds >= 0),
    manual INTEGER NOT NULL DEFAULT 0 CHECK (manual IN (0, 1)),
    note TEXT NOT NULL DEFAULT '',
    ran_by TEXT NOT NULL DEFAULT '',
    CHECK (finished_at >= started_at)
);
CREATE INDEX idx_scheduled_job_runs_job
    ON scheduled_job_runs(job_id, id);
CREATE INDEX idx_scheduled_job_runs_status
    ON scheduled_job_runs(status, id);
"""

JOBS_TABLES: tuple[str, ...] = ("scheduled_jobs", "scheduled_job_runs")


apply_jobs_schema, jobs_present, require_jobs_schema = schema_functions(
    name="jobs",
    label="scheduled jobs",
    table_label="scheduled job",
    tables=JOBS_TABLES,
    ddl=JOBS_DDL,
    missing=(
        "scheduled job tables are missing from this database; "
        "upgrade Frostline so the scheduled jobs migration runs"
    ),
    plural=True,
)
