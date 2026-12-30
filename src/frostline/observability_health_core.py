"""Core domain checks for the health verdict.

Split out of :mod:`frostline.observability_health` alongside the
operations checks: quality, maintenance, transfer, energy, SLA,
and returns red flags, each skipped when its tables are absent.
The shared check helpers live here so the remaining checks in
``observability_health`` build their verdicts the same way.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.timeutil import format_ts


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def core_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Quality, maintenance, transfer, energy, SLA, and returns checks."""
    checks: list[dict[str, Any]] = []
    if _table_exists(conn, "quality_nonconformances"):
        critical = _scalar(
            conn,
            "SELECT COUNT(*) FROM quality_nonconformances "
            "WHERE severity = 'critical' AND status IN ('open', 'contained')",
        )
        overdue = _scalar(
            conn,
            "SELECT COUNT(*) FROM quality_corrective_actions "
            "WHERE status IN ('open', 'in_progress', 'awaiting_verification') "
            "AND due_date < ?",
            (today,),
        ) + _scalar(
            conn,
            "SELECT COUNT(*) FROM quality_inspections "
            "WHERE status IN ('scheduled', 'in_progress') AND scheduled_for < ?",
            (today,),
        )
        checks.append(
            _check(
                "quality_alerts",
                "degraded" if critical or overdue else "ok",
                f"{critical} critical nonconformance(s) open, "
                f"{overdue} inspection(s)/action(s) overdue",
                critical_open=critical,
                overdue=overdue,
            )
        )
    if _table_exists(conn, "maintenance_equipment"):
        plans = _scalar(
            conn,
            "SELECT COUNT(*) FROM maintenance_plans WHERE status = 'active' AND next_due_on < ?",
            (today,),
        )
        calibration = _scalar(
            conn,
            "SELECT COUNT(*) FROM sensors WHERE status = 'active' "
            "AND calibration_due_at != '' AND substr(calibration_due_at, 1, 10) < ?",
            (today,),
        )
        out_of_service = _scalar(
            conn,
            "SELECT COUNT(*) FROM maintenance_equipment WHERE status = 'out_of_service'",
        )
        checks.append(
            _check(
                "maintenance_alerts",
                "degraded" if plans or calibration or out_of_service else "ok",
                f"{plans} maintenance plan(s) overdue, "
                f"{calibration} sensor calibration(s) overdue, "
                f"{out_of_service} equipment out of service",
                plans_overdue=plans,
                calibration_overdue=calibration,
                out_of_service=out_of_service,
            )
        )
    if _table_exists(conn, "site_transfers"):
        stale = _scalar(
            conn,
            "SELECT COUNT(*) FROM site_transfers "
            "WHERE status IN ('dispatched', 'partially_received') "
            "AND dispatched_at != '' AND dispatched_at < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        checks.append(
            _check(
                "transfers_in_transit",
                "degraded" if stale else "ok",
                f"{stale} transfer(s) in transit for over 7 days",
                count=stale,
            )
        )
    if _table_exists(conn, "energy_meters"):
        cutoff_30d = format_ts(moment - timedelta(days=30))
        stale_meters = _scalar(
            conn,
            "SELECT COUNT(*) FROM energy_meters m WHERE m.status = 'active' "
            "AND m.created_at < ? AND NOT EXISTS "
            "(SELECT 1 FROM energy_meter_readings r WHERE r.meter_id = m.id "
            "AND r.read_at >= ?)",
            (cutoff_30d, cutoff_30d),
        )
        dead_scope = _scalar(
            conn,
            "SELECT COUNT(*) FROM energy_meters m "
            "LEFT JOIN chambers ch ON ch.id = m.chamber_id "
            "LEFT JOIN sites s ON s.id = m.site_id "
            "WHERE m.status = 'active' AND (ch.status = 'decommissioned' "
            "OR s.status = 'closed')",
        )
        checks.append(
            _check(
                "energy_alerts",
                "degraded" if stale_meters or dead_scope else "ok",
                f"{stale_meters} active meter(s) without a reading in "
                f"30 days, {dead_scope} active meter(s) on a "
                "decommissioned chamber or closed site",
                stale_meters=stale_meters,
                dead_scope_meters=dead_scope,
            )
        )
    if _table_exists(conn, "customer_service_levels"):
        closed = _scalar(
            conn,
            "SELECT COUNT(*) FROM customer_service_levels s "
            "JOIN customers c ON c.id = s.customer_id WHERE c.status = 'closed'",
        )
        checks.append(
            _check(
                "sla_alerts",
                "degraded" if closed else "ok",
                f"{closed} service level(s) configured for closed customers",
                closed_customer_levels=closed,
            )
        )
    if _table_exists(conn, "return_authorizations"):
        stale = _scalar(
            conn,
            "SELECT COUNT(*) FROM return_authorizations "
            "WHERE status IN ('authorized', 'received') AND authorized_at < ?",
            (format_ts(moment - timedelta(days=30)),),
        )
        closed_customer = _scalar(
            conn,
            "SELECT COUNT(*) FROM return_authorizations r "
            "JOIN customers c ON c.id = r.customer_id "
            "WHERE c.status = 'closed' "
            "AND r.status IN ('authorized', 'received', 'inspected')",
        )
        checks.append(
            _check(
                "returns_alerts",
                "degraded" if stale or closed_customer else "ok",
                f"{stale} return(s) open for over 30 days, "
                f"{closed_customer} open return(s) for closed customers",
                stale_open=stale,
                closed_customer_open=closed_customer,
            )
        )
    return checks
