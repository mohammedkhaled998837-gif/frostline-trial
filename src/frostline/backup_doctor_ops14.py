"""Operations findings for ``doctor`` (templates, scheduled jobs).

Split out of :mod:`frostline.backup_doctor_ops13` at the version
seam: every check is skipped when its tables are absent, so
older databases still get a report. Errors mean the data itself
is inconsistent (a template whose current-version pointer names
no saved wording, a version whose placeholder list is not a JSON
array, a job whose counters disagree with its run ledger);
warnings mean operations need attention (enabled jobs overdue
by more than their own interval, jobs failing repeatedly).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _make_check, _table_exists
from frostline.timeutil import format_ts

# Shared with observability_health so doctor and the health
# verdict can never disagree about what needs attention.
TEMPLATE_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM message_templates t WHERE "
    "t.updated_at < t.created_at OR t.key != lower(t.key) "
    "OR NOT EXISTS (SELECT 1 FROM message_template_versions v "
    "WHERE v.template_id = t.id AND v.version = t.current_version)"
)
TEMPLATE_VERSION_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM message_template_versions v "
    "JOIN message_templates t ON t.id = v.template_id WHERE "
    "v.created_at < t.created_at "
    "OR json_valid(v.placeholders) = 0 "
    "OR json_type(v.placeholders) != 'array' "
    "OR (t.channel = 'email' AND v.subject = '') "
    "OR (t.channel = 'sms' AND v.subject != '')"
)
JOB_INCOHERENT_SQL = (
    "SELECT COUNT(*) FROM scheduled_jobs j WHERE "
    "j.updated_at < j.created_at "
    "OR j.total_runs != (SELECT COUNT(*) FROM scheduled_job_runs r "
    "WHERE r.job_id = j.id) "
    "OR j.total_failures != (SELECT COUNT(*) FROM scheduled_job_runs r "
    "WHERE r.job_id = j.id AND r.status = 'failure') "
    "OR j.last_run_at != COALESCE((SELECT MAX(r.finished_at) "
    "FROM scheduled_job_runs r WHERE r.job_id = j.id), '') "
    "OR (j.last_status = 'success') != "
    "(j.total_runs > 0 AND j.consecutive_failures = 0) "
    "OR EXISTS (SELECT 1 FROM scheduled_job_runs r "
    "WHERE r.job_id = j.id AND (r.started_at < j.created_at "
    "OR CAST((julianday(r.finished_at) - julianday(r.started_at)) "
    "* 86400 + 0.5 AS INTEGER) != r.duration_seconds))"
)
# Overdue by more than the job's own interval: a daily job an
# hour late is noise, a daily job two days late is a missed run.
JOB_OVERDUE_SQL = (
    "SELECT COUNT(*) FROM scheduled_jobs WHERE enabled = 1 "
    "AND datetime(next_run_at, '+' || interval_minutes || ' minutes') < ?"
)
JOB_FAILING_SQL = (
    "SELECT COUNT(*) FROM scheduled_jobs WHERE enabled = 1 AND consecutive_failures >= 3"
)


def ops14_findings(conn: sqlite3.Connection, add: Any, *, moment: datetime) -> None:
    """Message-template and scheduled-job findings."""
    check = _make_check(conn, add)
    now = format_ts(moment)
    if _table_exists(conn, "message_templates") and _table_exists(
        conn, "message_template_versions"
    ):
        check(
            "error",
            "message_template_incoherent",
            "templates or versions whose pointer, stamps, or placeholder lists disagree",
            f"SELECT ({TEMPLATE_INCOHERENT_SQL}) + ({TEMPLATE_VERSION_INCOHERENT_SQL})",
        )
    if _table_exists(conn, "scheduled_jobs"):
        if _table_exists(conn, "scheduled_job_runs"):
            check(
                "error",
                "scheduled_job_incoherent",
                "scheduled jobs whose counters or stamps disagree with their run ledger",
                JOB_INCOHERENT_SQL,
            )
        check(
            "warning",
            "scheduled_job_overdue",
            "enabled jobs overdue by more than their own interval",
            JOB_OVERDUE_SQL,
            (now,),
        )
        check(
            "warning",
            "scheduled_job_failing",
            "enabled jobs with three or more consecutive failures",
            JOB_FAILING_SQL,
        )
