"""The ``doctor`` health check over a live Frostline database.

``doctor`` looks for the inconsistencies a busy warehouse accumulates:
expired lots still marked available, excursions nobody acknowledged,
sensors gone silent, invoices past due but never flagged, orders
stuck in picking, transfers stuck in transit, overdue inspections,
corrective actions, maintenance plans, work orders, stale or
backwards energy meters, service levels on closed customers, stale
open returns, negative pallet ledgers, and overdue tempering jobs.
Findings
carry a severity; errors mean the data itself is inconsistent,
warnings mean operations need attention. Domain checks are skipped
when their tables are absent, so an older database still gets a
report (plus its schema-version warning) instead of a crash.

Split out of :mod:`frostline.backup`, which re-exports ``doctor`` and
``parse_moment`` so existing callers keep one entry point. The
warning-severity checks live in
:mod:`frostline.backup_doctor_warnings`; ``doctor`` calls them at
the point they always ran, so finding order is unchanged.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline import db as db_module
from frostline.backup_doctor_domains import _count, _domain_findings
from frostline.backup_doctor_ops import ops_findings
from frostline.backup_doctor_warnings import _warning_findings
from frostline.timeutil import format_ts, parse_ts, utcnow


def doctor(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Health findings for the database; see the module docstring."""
    moment = now or utcnow()
    today = moment.date().isoformat()
    cutoff_24h = format_ts(moment - timedelta(hours=24))
    cutoff_48h = format_ts(moment - timedelta(hours=48))
    findings: list[dict[str, Any]] = []

    def add(severity: str, check: str, message: str, count: int) -> None:
        if count > 0:
            findings.append(
                {"severity": severity, "check": check, "message": message, "count": count}
            )

    findings.extend(
        {"severity": "error", "check": "integrity", "message": problem, "count": 1}
        for problem in db_module.integrity_check(conn)
    )

    version = db_module.schema_version(conn)
    if version > db_module.SCHEMA_VERSION:
        add(
            "error",
            "schema_version",
            f"schema version {version} is newer than supported {db_module.SCHEMA_VERSION}",
            1,
        )
    elif version < db_module.SCHEMA_VERSION:
        add(
            "warning",
            "schema_version",
            f"schema version {version} is behind supported {db_module.SCHEMA_VERSION}; "
            "reopening the database migrates it",
            1,
        )

    add(
        "error",
        "reserved_exceeds_stock",
        "stock rows reserve more units than they hold",
        _count(conn, "SELECT COUNT(*) FROM stock WHERE reserved_units > qty_units"),
    )
    add(
        "error",
        "negative_quantities",
        "stock rows hold a negative quantity",
        _count(conn, "SELECT COUNT(*) FROM stock WHERE qty_units < 0 OR reserved_units < 0"),
    )
    add(
        "error",
        "location_over_capacity",
        "locations hold more units than their capacity",
        _count(
            conn,
            "SELECT COUNT(*) FROM locations l WHERE l.capacity_units > 0 AND "
            "(SELECT COALESCE(SUM(qty_units), 0) FROM stock s "
            "WHERE s.location_id = l.id) > l.capacity_units",
        ),
    )
    add(
        "error",
        "invoice_total_mismatch",
        "invoices whose total is not subtotal plus tax",
        _count(
            conn,
            "SELECT COUNT(*) FROM invoices WHERE status != 'void' "
            "AND total_cents != subtotal_cents + tax_cents",
        ),
    )
    add(
        "error",
        "invoice_overpaid",
        "invoices paid beyond their total",
        _count(
            conn,
            "SELECT COUNT(*) FROM invoices WHERE status != 'void' AND paid_cents > total_cents",
        ),
    )
    add(
        "error",
        "critical_excursion_unresolved",
        "critical temperature excursions are still unresolved",
        _count(
            conn,
            "SELECT COUNT(*) FROM excursions WHERE severity = 'critical' "
            "AND status IN ('open', 'acknowledged')",
        ),
    )

    _warning_findings(
        conn,
        add,
        findings,
        today=today,
        moment=moment,
        cutoff_24h=cutoff_24h,
        cutoff_48h=cutoff_48h,
    )

    _domain_findings(conn, add, today=today, moment=moment, cutoff_48h=cutoff_48h)
    ops_findings(conn, add, moment=moment)

    errors = sum(1 for finding in findings if finding["severity"] == "error")
    warnings = sum(1 for finding in findings if finding["severity"] == "warning")
    return {
        "generated_at": format_ts(moment),
        "schema_version": version,
        "supported_schema_version": db_module.SCHEMA_VERSION,
        "ok": errors == 0,
        "error_count": errors,
        "warning_count": warnings,
        "findings": findings,
        "table_counts": db_module.table_counts(conn),
    }


def parse_moment(text: str) -> datetime:
    """Parse an operator timestamp for doctor's ``--now`` override."""
    return parse_ts(text, field="now")
