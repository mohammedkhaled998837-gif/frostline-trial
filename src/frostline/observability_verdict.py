"""The one-call health verdict behind ``observability.health_check``.

Answers "should a supervisor worry?": database reachability, schema
version, integrity, free disk space, and the operational red flags
(critical excursions, overdue invoices, stuck orders), folding in
the deeper ``doctor`` findings instead of duplicating them. The
result is ``ok``, ``degraded``, or ``down`` with a per-check
breakdown. Re-exported from :mod:`frostline.observability` so
callers keep one import.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import frostline
from frostline import backup as backup_module
from frostline import db as db_module
from frostline.observability_health import domain_health_checks
from frostline.timeutil import format_ts, utcnow

HEALTH_STATUSES = ("ok", "degraded", "down")
# Free-space thresholds for the database directory. A cold store that
# cannot write readings or invoices is down; one that will fill up
# this quarter is merely degraded.
DISK_DOWN_BYTES = 50 * 1024 * 1024
DISK_DEGRADED_BYTES = 500 * 1024 * 1024


def health_exit_code(status: str) -> int:
    """Process exit code for a health status: ok 0, degraded 1, down 2."""
    return {"ok": 0, "degraded": 1, "down": 2}.get(status, 2)


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def health_check(
    conn: sqlite3.Connection,
    *,
    db_path: str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One-call health verdict with a per-check breakdown.

    ``down`` means Frostline cannot be trusted to record operations
    (database unreachable, schema from the future, integrity failure,
    disk effectively full). ``degraded`` means it works but a human
    should look soon (critical excursion unresolved, overdue money,
    stuck picking, doctor warnings, disk filling). Anything else is
    ``ok``.
    """
    moment = now or utcnow()
    today = moment.date().isoformat()
    checks: list[dict[str, Any]] = []

    try:
        conn.execute("SELECT 1").fetchone()
    except sqlite3.Error as exc:
        checks.append(_check("database", "down", f"database query failed: {exc}"))
        return _health_result(moment, checks)
    checks.append(_check("database", "ok", "database reachable"))

    version = db_module.schema_version(conn)
    if version > db_module.SCHEMA_VERSION:
        checks.append(
            _check(
                "schema_version",
                "down",
                f"schema version {version} is newer than supported {db_module.SCHEMA_VERSION}",
                schema_version=version,
                supported_schema_version=db_module.SCHEMA_VERSION,
            )
        )
    elif version < db_module.SCHEMA_VERSION:
        checks.append(
            _check(
                "schema_version",
                "degraded",
                f"schema version {version} is behind supported "
                f"{db_module.SCHEMA_VERSION}; reopening migrates it",
                schema_version=version,
                supported_schema_version=db_module.SCHEMA_VERSION,
            )
        )
    else:
        checks.append(
            _check(
                "schema_version",
                "ok",
                f"schema version {version}",
                schema_version=version,
                supported_schema_version=db_module.SCHEMA_VERSION,
            )
        )

    quick = [str(row[0]) for row in conn.execute("PRAGMA quick_check")]
    fk_violations = _scalar(conn, "SELECT COUNT(*) FROM pragma_foreign_key_check")
    if quick != ["ok"] or fk_violations:
        problems = [entry for entry in quick if entry != "ok"]
        if fk_violations:
            problems.append(f"{fk_violations} foreign key violation(s)")
        checks.append(_check("integrity", "down", "; ".join(problems)))
    else:
        checks.append(_check("integrity", "ok", "quick_check and foreign keys clean"))

    checks.append(_disk_check(db_path))

    critical = _scalar(
        conn,
        "SELECT COUNT(*) FROM excursions WHERE severity = 'critical' "
        "AND status IN ('open', 'acknowledged')",
    )
    checks.append(
        _check(
            "critical_excursions",
            "degraded" if critical else "ok",
            f"{critical} critical excursion(s) unresolved",
            count=critical,
        )
    )

    overdue = _scalar(
        conn,
        "SELECT COUNT(*) FROM invoices WHERE paid_cents < total_cents AND ("
        "status = 'overdue' OR (status = 'issued' AND due_at != '' "
        "AND substr(due_at, 1, 10) < ?))",
        (today,),
    )
    checks.append(
        _check(
            "overdue_invoices",
            "degraded" if overdue else "ok",
            f"{overdue} invoice(s) overdue and unpaid",
            count=overdue,
        )
    )

    cutoff_48h = format_ts(moment - timedelta(hours=48))
    stuck = _scalar(
        conn,
        "SELECT COUNT(*) FROM orders WHERE status = 'picking' AND created_at < ?",
        (cutoff_48h,),
    )
    checks.append(
        _check(
            "stuck_orders",
            "degraded" if stuck else "ok",
            f"{stuck} order(s) in picking for over 48 hours",
            count=stuck,
        )
    )

    checks.extend(domain_health_checks(conn, today=today, moment=moment))

    report = backup_module.doctor(conn, now=moment)
    # Doctor rates an unresolved critical excursion as an error, but
    # operationally that is "degraded, page a human" (and it has its
    # own check above), not "the system cannot record operations".
    # Data-integrity errors are what make health go down.
    integrity_errors = [
        finding
        for finding in report["findings"]
        if finding["severity"] == "error" and finding["check"] != "critical_excursion_unresolved"
    ]
    if integrity_errors:
        doctor_status = "down"
    elif report["error_count"] or report["warning_count"]:
        doctor_status = "degraded"
    else:
        doctor_status = "ok"
    checks.append(
        _check(
            "doctor",
            doctor_status,
            f"{report['error_count']} error(s), {report['warning_count']} warning(s); "
            "run 'frostline doctor' for findings",
            error_count=report["error_count"],
            warning_count=report["warning_count"],
        )
    )
    return _health_result(moment, checks)


def _disk_check(db_path: str | Path | None) -> dict[str, Any]:
    if db_path is None or str(db_path) == ":memory:":
        return _check("disk_space", "ok", "in-memory database; no disk to fill")
    directory = Path(db_path).expanduser().parent
    target = directory if str(directory) not in ("", ".") else Path.cwd()
    try:
        usage = shutil.disk_usage(target)
    except OSError as exc:
        return _check("disk_space", "degraded", f"cannot stat {target}: {exc}")
    free_mb = usage.free // (1024 * 1024)
    if usage.free < DISK_DOWN_BYTES:
        status = "down"
    elif usage.free < DISK_DEGRADED_BYTES:
        status = "degraded"
    else:
        status = "ok"
    return _check(
        "disk_space",
        status,
        f"{free_mb} MiB free on the database volume",
        free_bytes=usage.free,
        total_bytes=usage.total,
    )


def _health_result(moment: datetime, checks: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = {check["status"] for check in checks}
    if "down" in statuses:
        status = "down"
    elif "degraded" in statuses:
        status = "degraded"
    else:
        status = "ok"
    return {
        "status": status,
        "version": frostline.__version__,
        "generated_at": format_ts(moment),
        "checks": checks,
    }
