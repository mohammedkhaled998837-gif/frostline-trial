"""Operations checks for the health verdict (templates, jobs).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the definitions are shared with ``doctor`` so
the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops14 import (
    JOB_FAILING_SQL,
    JOB_INCOHERENT_SQL,
    JOB_OVERDUE_SQL,
    TEMPLATE_INCOHERENT_SQL,
    TEMPLATE_VERSION_INCOHERENT_SQL,
)
from frostline.observability_health_ops4 import _check
from frostline.timeutil import format_ts


def ops14_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Template coherence and scheduled-job red flags."""
    del today  # the job windows are timestamp-based
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "message_templates") and _table_exists(
        conn, "message_template_versions"
    ):
        incoherent = _count(conn, TEMPLATE_INCOHERENT_SQL) + _count(
            conn, TEMPLATE_VERSION_INCOHERENT_SQL
        )
        checks.append(
            _check(
                "message_templates_alerts",
                "degraded" if incoherent else "ok",
                f"{incoherent} template(s) or version(s) whose "
                "pointer, stamps, or placeholders disagree",
                incoherent_templates=incoherent,
            )
        )
    if _table_exists(conn, "scheduled_jobs"):
        incoherent = (
            _count(conn, JOB_INCOHERENT_SQL) if _table_exists(conn, "scheduled_job_runs") else 0
        )
        overdue = _count(conn, JOB_OVERDUE_SQL, (format_ts(moment),))
        failing = _count(conn, JOB_FAILING_SQL)
        checks.append(
            _check(
                "scheduled_jobs_alerts",
                "degraded" if incoherent or overdue or failing else "ok",
                f"{incoherent} job(s) disagreeing with their ledger, "
                f"{overdue} overdue past their interval, "
                f"{failing} failing repeatedly",
                incoherent_jobs=incoherent,
                overdue_jobs=overdue,
                failing_jobs=failing,
            )
        )
    return checks
