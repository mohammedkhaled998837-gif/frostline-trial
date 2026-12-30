"""Operations checks for the health verdict (mapping, purchasing,
cross-dock).

Split out of :mod:`frostline.observability_health` alongside the
earlier operations checks: each check is skipped when its tables
are absent, and the overdue and dwell definitions are shared
with ``doctor`` so the two verdicts can never disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_domains import _count, _table_exists
from frostline.backup_doctor_ops4 import (
    CALIBRATION_DUE_SQL,
    CROSSDOCK_DWELL_BREACH_SQL,
    SUPPLIER_INVOICE_OVERDUE_SQL,
)
from frostline.timeutil import format_ts


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def ops4_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Mapping, purchasing, and cross-dock red flags."""
    checks: list[dict[str, Any]] = []
    now = format_ts(moment)
    if _table_exists(conn, "mapping_studies"):
        overdue = _count(conn, CALIBRATION_DUE_SQL, (now,))
        stale = _count(
            conn,
            "SELECT COUNT(*) FROM mapping_studies WHERE status = 'running' AND window_end < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        checks.append(
            _check(
                "mapping_alerts",
                "degraded" if overdue or stale else "ok",
                f"{overdue} sensor(s) due calibration, "
                f"{stale} mapping study(ies) running past their window",
                calibration_overdue=overdue,
                stale_running_studies=stale,
            )
        )
    if _table_exists(conn, "purchase_orders"):
        overdue = _count(conn, SUPPLIER_INVOICE_OVERDUE_SQL, (today,))
        expected = _count(
            conn,
            "SELECT COUNT(*) FROM purchase_orders "
            "WHERE status IN ('approved', 'partially_received') "
            "AND expected_at != '' AND expected_at < ?",
            (today,),
        )
        checks.append(
            _check(
                "purchasing_alerts",
                "degraded" if overdue or expected else "ok",
                f"{overdue} supplier invoice(s) past due, "
                f"{expected} purchase order(s) past their expected date",
                overdue_invoices=overdue,
                overdue_orders=expected,
            )
        )
    if _table_exists(conn, "crossdock_flows"):
        breaches = _count(conn, CROSSDOCK_DWELL_BREACH_SQL, (now,))
        exceptions = _count(
            conn,
            "SELECT COUNT(*) FROM crossdock_flows WHERE status = 'exception' AND planned_at < ?",
            (format_ts(moment - timedelta(days=1)),),
        )
        checks.append(
            _check(
                "crossdock_alerts",
                "degraded" if breaches or exceptions else "ok",
                f"{breaches} cross-dock flow(s) past lane dwell SLA, "
                f"{exceptions} on exception hold over a day",
                dwell_breaches=breaches,
                stale_exceptions=exceptions,
            )
        )
    return checks
