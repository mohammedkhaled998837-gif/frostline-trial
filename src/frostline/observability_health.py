"""Domain red-flag checks folded into the health verdict.

``observability.health_check`` owns the verdict;
``observability_health_core`` owns the quality, maintenance,
transfer, energy, SLA, and returns checks, and this module owns
the pallets, tempering, labour, dock, tempering-billing, claims,
waves, and recall checks so neither half grows unwieldy. Each
check is skipped when its tables are absent, so health on an older
database reports the schema gap instead of crashing on a missing
table.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.backup_doctor_ops import (
    PALLET_NEGATIVE_STOCK_SQL,
    TEMPERING_BILLING_VOID_LINK_SQL,
    TEMPERING_JOB_UNBILLED_STALE_SQL,
)
from frostline.observability_health_commercial import commercial_health_checks
from frostline.observability_health_holds import (
    ops26_health_checks,
    ops27_health_checks,
    ops28_health_checks,
    ops29_health_checks,
    ops30_health_checks,
    ops31_health_checks,
    ops32_health_checks,
    ops33_health_checks,
    ops34_health_checks,
    ops35_health_checks,
    ops36_health_checks,
    ops37_health_checks,
    ops38_health_checks,
)
from frostline.observability_health_ops import ops_health_checks
from frostline.observability_health_ops3 import ops3_health_checks
from frostline.observability_health_ops4 import ops4_health_checks
from frostline.observability_health_ops5 import ops5_health_checks
from frostline.observability_health_ops6 import ops6_health_checks
from frostline.observability_health_ops7 import ops7_health_checks
from frostline.observability_health_ops8 import ops8_health_checks
from frostline.observability_health_ops9 import ops9_health_checks
from frostline.observability_health_ops10 import ops10_health_checks
from frostline.observability_health_ops11 import ops11_health_checks
from frostline.observability_health_ops12 import ops12_health_checks
from frostline.observability_health_ops13 import ops13_health_checks
from frostline.observability_health_ops14 import ops14_health_checks
from frostline.observability_health_ops15 import ops15_health_checks
from frostline.observability_health_ops16 import ops16_health_checks
from frostline.observability_health_ops17 import ops17_health_checks
from frostline.observability_health_ops18 import ops18_health_checks
from frostline.observability_health_ops19_25 import (
    ops19_health_checks,
    ops20_health_checks,
    ops21_health_checks,
    ops22_health_checks,
    ops23_health_checks,
    ops24_health_checks,
    ops25_health_checks,
)
from frostline.timeutil import format_ts


def domain_health_checks(
    conn: sqlite3.Connection, *, today: str, moment: datetime
) -> list[dict[str, Any]]:
    """Quality, maintenance, transfer, energy, SLA, and ops checks."""
    checks = core_health_checks(conn, today=today, moment=moment)
    if _table_exists(conn, "pallet_types"):
        negative = _scalar(conn, PALLET_NEGATIVE_STOCK_SQL)
        checks.append(
            _check(
                "pallets_alerts",
                "degraded" if negative else "ok",
                f"{negative} pallet type(s) with negative ledger stock",
                negative_stock_types=negative,
            )
        )
    if _table_exists(conn, "tempering_jobs"):
        overdue = _scalar(
            conn,
            "SELECT COUNT(*) FROM tempering_jobs "
            "WHERE (status = 'running' AND scheduled_end_at < ?) "
            "OR (status = 'scheduled' AND scheduled_start_at < ?)",
            (format_ts(moment), format_ts(moment - timedelta(days=1))),
        )
        dead_chamber = _scalar(
            conn,
            "SELECT COUNT(*) FROM tempering_jobs j "
            "JOIN chambers ch ON ch.id = j.chamber_id "
            "WHERE j.status IN ('scheduled', 'running') "
            "AND ch.status != 'active'",
        )
        checks.append(
            _check(
                "tempering_alerts",
                "degraded" if overdue or dead_chamber else "ok",
                f"{overdue} tempering job(s) overdue, "
                f"{dead_chamber} open job(s) in a non-active chamber",
                overdue_jobs=overdue,
                dead_chamber_jobs=dead_chamber,
            )
        )

    if _table_exists(conn, "labour_workers"):
        inactive_live = _scalar(
            conn,
            "SELECT COUNT(*) FROM labour_tasks t "
            "JOIN labour_workers w ON w.id = t.worker_id "
            "WHERE t.status IN ('assigned', 'in_progress') "
            "AND w.status != 'active'",
        )
        stale_open = _scalar(
            conn,
            "SELECT COUNT(*) FROM labour_tasks WHERE status = 'open' AND created_at < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        checks.append(
            _check(
                "labour_alerts",
                "degraded" if inactive_live or stale_open else "ok",
                f"{inactive_live} live task(s) held by inactive "
                f"workers, {stale_open} task(s) open over 7 days",
                inactive_worker_live_tasks=inactive_live,
                stale_open_tasks=stale_open,
            )
        )
    if _table_exists(conn, "dock_doors"):
        no_show = _scalar(
            conn,
            "SELECT COUNT(*) FROM dock_appointments WHERE status = 'booked' AND window_end < ?",
            (format_ts(moment - timedelta(minutes=30)),),
        )
        long_dwell = _scalar(
            conn,
            "SELECT COUNT(*) FROM dock_appointments "
            "WHERE status IN ('checked_in', 'loading') "
            "AND arrived_at != '' AND arrived_at < ?",
            (format_ts(moment - timedelta(hours=24)),),
        )
        checks.append(
            _check(
                "dock_alerts",
                "degraded" if no_show or long_dwell else "ok",
                f"{no_show} booked appointment(s) past no-show "
                f"grace, {long_dwell} truck(s) dwelling over 24 hours",
                no_show_overdue=no_show,
                long_dwell_trucks=long_dwell,
            )
        )
    if _table_exists(conn, "tempering_job_billing"):
        void_links = _scalar(conn, TEMPERING_BILLING_VOID_LINK_SQL)
        unbilled = _scalar(
            conn,
            TEMPERING_JOB_UNBILLED_STALE_SQL,
            (format_ts(moment - timedelta(days=30)),),
        )
        checks.append(
            _check(
                "tempering_billing_alerts",
                "degraded" if void_links or unbilled else "ok",
                f"{void_links} active billing link(s) on void "
                f"invoices, {unbilled} tempering charge(s) "
                "unbilled over 30 days",
                void_invoice_links=void_links,
                unbilled_stale_jobs=unbilled,
            )
        )
    for extend in (
        ops_health_checks,
        commercial_health_checks,
        ops3_health_checks,
        ops4_health_checks,
        ops5_health_checks,
        ops6_health_checks,
        ops7_health_checks,
        ops8_health_checks,
        ops9_health_checks,
        ops10_health_checks,
        ops11_health_checks,
        ops12_health_checks,
        ops13_health_checks,
        ops14_health_checks,
        ops15_health_checks,
        ops16_health_checks,
        ops17_health_checks,
        ops18_health_checks,
        ops19_health_checks,
        ops20_health_checks,
        ops21_health_checks,
        ops22_health_checks,
        ops23_health_checks,
        ops24_health_checks,
        ops25_health_checks,
        ops26_health_checks,
        ops27_health_checks,
        ops28_health_checks,
        ops29_health_checks,
        ops30_health_checks,
        ops31_health_checks,
        ops32_health_checks,
        ops33_health_checks,
        ops34_health_checks,
        ops35_health_checks,
        ops36_health_checks,
        ops37_health_checks,
        ops38_health_checks,
    ):
        checks.extend(extend(conn, today=today, moment=moment))
    return checks


from frostline.observability_health_core import (  # noqa: E402
    _check,
    _scalar,
    _table_exists,
    core_health_checks,
)
