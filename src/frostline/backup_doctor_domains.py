"""Domain findings for the ``doctor`` health check.

Sites, quality, maintenance, energy, and SLA consistency checks,
split out of :mod:`frostline.backup_doctor`. Every check is skipped
when its tables are absent, so older databases still get a report.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from frostline.sql_identifiers import sql_identifier
from frostline.timeutil import format_ts

# Two validity windows (aliases a/b, open end stored as '') overlap.
WINDOW_OVERLAP_SQL = (
    "a.valid_from <= CASE WHEN b.valid_to = '' "
    "THEN '9999-12-31' ELSE b.valid_to END "
    "AND b.valid_from <= CASE WHEN a.valid_to = '' "
    "THEN '9999-12-31' ELSE a.valid_to END"
)


def _count(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _codes(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = (), limit: int = 10
) -> list[str]:
    return [str(row[0]) for row in conn.execute(sql, params).fetchmany(limit)]


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _make_check(conn: sqlite3.Connection, add: Any) -> Any:
    """The ``check`` closure every findings module reports through.

    ``check(severity, name, message, sql, params)`` counts the rows
    ``sql`` matches and hands the finding to ``add``; defined once
    here so the doctor modules cannot drift on what a check is.
    """

    def check(
        severity: str, name: str, message: str, sql: str, params: tuple[object, ...] = ()
    ) -> None:
        add(severity, name, message, _count(conn, sql, params))

    return check


def _findings_context(conn: sqlite3.Connection, add: Any, moment: datetime) -> tuple[Any, str, str]:
    """Check closure plus now/today stamps every findings module opens with."""
    now = format_ts(moment)
    return _make_check(conn, add), now, now[:10]


def _hold_incoherent_sql(
    table: str,
    code_column: str,
    *,
    before_reason: str = "",
    after_note: str,
) -> str:
    """Incoherent-row count for a hold register (credit/quarantine).

    The shared shape mirrors what the hold services store: an
    upper-case register code, spacing-collapsed reason and notes,
    and release stamps agreeing with the status and with the last
    update. ``before_reason`` and ``after_note`` carry the clauses
    only one register has (a zone kind, an exposure, a review
    date), each a complete ``OR ...`` fragment with a trailing
    space, in the position that register's check has always had.
    """
    table = sql_identifier(table, field="table")
    code_column = sql_identifier(code_column, field="code column")
    return (
        f"SELECT COUNT(*) FROM {table} WHERE "  # noqa: S608 - guarded identifiers
        "updated_at < created_at "
        f"OR {code_column} != trim({code_column}) OR length({code_column}) > 64 "
        f"OR substr({code_column}, 1, 1) NOT GLOB '[A-Z0-9]' "
        f"OR {code_column} GLOB '*[^A-Z0-9._/-]*' "
        f"{before_reason}"
        "OR reason = '' OR reason != trim(reason) OR length(reason) > 200 "
        "OR reason GLOB '*  *' "
        "OR note != trim(note) OR length(note) > 200 OR note GLOB '*  *' "
        f"{after_note}"
        "OR status NOT IN ('active', 'released') "
        "OR (status = 'released') != (released_at != '') "
        "OR (status = 'released') != (released_by != '') "
        "OR status = 'active' AND release_note != '' "
        "OR released_at != '' AND released_at < created_at "
        "OR released_at != '' AND released_at != updated_at "
        "OR released_by != '' AND released_by != updated_by "
        "OR release_note != trim(release_note) OR length(release_note) > 200 "
        "OR release_note GLOB '*  *' "
        "OR created_by = '' OR created_by != trim(created_by) "
        "OR length(created_by) > 80 "
        "OR updated_by = '' OR updated_by != trim(updated_by) "
        "OR length(updated_by) > 80 "
        "OR released_by != trim(released_by) OR length(released_by) > 80"
    )


def _hold_two_active_sql(table: str, code_column: str) -> str:
    """Pairs of active holds standing on one register code."""
    table = sql_identifier(table, field="table")
    code_column = sql_identifier(code_column, field="code column")
    return (
        f"SELECT COUNT(*) FROM {table} a "  # noqa: S608 - guarded identifiers
        f"JOIN {table} b ON b.{code_column} = a.{code_column} "
        "AND b.id > a.id AND b.status = 'active' "
        "WHERE a.status = 'active'"
    )


def _hold_orphan_sql(table: str, code_column: str, register_table: str, register_alias: str) -> str:
    """Holds whose register code the register does not know."""
    table = sql_identifier(table, field="table")
    code_column = sql_identifier(code_column, field="code column")
    register_table = sql_identifier(register_table, field="register table")
    register_alias = sql_identifier(register_alias, field="register alias")
    return (
        f"SELECT COUNT(*) FROM {table} h "  # noqa: S608 - guarded identifiers
        "WHERE NOT EXISTS ("
        f"SELECT 1 FROM {register_table} {register_alias} "
        f"WHERE {register_alias}.code = h.{code_column})"
    )


def _hold_register_warning_sql(
    table: str,
    code_column: str,
    register_table: str,
    register_alias: str,
    register_status: str,
) -> str:
    """Active holds left standing on a retired register entry."""
    table = sql_identifier(table, field="table")
    code_column = sql_identifier(code_column, field="code column")
    register_table = sql_identifier(register_table, field="register table")
    register_alias = sql_identifier(register_alias, field="register alias")
    register_status = sql_identifier(register_status, field="register status")
    return (
        f"SELECT COUNT(*) FROM {table} h "  # noqa: S608 - guarded identifiers
        f"JOIN {register_table} {register_alias} "
        f"ON {register_alias}.code = h.{code_column} "
        f"WHERE h.status = 'active' AND {register_alias}.status = '{register_status}'"
    )


def _hold_register_findings(
    conn: sqlite3.Connection,
    add: Any,
    *,
    table: str,
    register_table: str,
    incoherent_sql: str,
    two_active_sql: str,
    orphan_sql: str,
    warning_sql: str,
    error_name: str,
    error_message: str,
    warning_name: str,
    warning_message: str,
) -> None:
    """The error/warning pair every hold register reports.

    Skipped entirely when the hold table is absent; the orphan
    term and the warning only join in when the register table is
    there to judge against, so older databases still get a report.
    """
    check = _make_check(conn, add)
    if _table_exists(conn, table):
        orphan = f" + ({orphan_sql})" if _table_exists(conn, register_table) else ""
        check(
            "error",
            error_name,
            error_message,
            f"SELECT ({incoherent_sql}) + ({two_active_sql}){orphan}",
        )
        if _table_exists(conn, register_table):
            check("warning", warning_name, warning_message, warning_sql)


def _domain_findings(
    conn: sqlite3.Connection,
    add: Any,
    *,
    today: str,
    moment: datetime,
    cutoff_48h: str,
) -> None:
    """Sites, quality, maintenance, energy, and SLA findings."""

    check = _make_check(conn, add)
    if _table_exists(conn, "sites"):
        check(
            "warning",
            "chamber_in_closed_site",
            "chambers assigned to a closed site",
            "SELECT COUNT(*) FROM chambers ch JOIN sites s ON s.id = ch.site_id "
            "WHERE s.status = 'closed'",
        )
        check(
            "warning",
            "transfer_in_transit_stale",
            "transfers dispatched more than 7 days ago and not received",
            "SELECT COUNT(*) FROM site_transfers "
            "WHERE status IN ('dispatched', 'partially_received') "
            "AND dispatched_at != '' AND dispatched_at < ?",
            (format_ts(moment - timedelta(days=7)),),
        )
        check(
            "error",
            "transfer_line_over_accounted",
            "transfer lines accounting for more units than dispatched",
            "SELECT COUNT(*) FROM site_transfer_lines "
            "WHERE qty_received + qty_damaged + qty_short > qty_dispatched "
            "OR qty_dispatched > qty_planned",
        )

    if _table_exists(conn, "quality_checklists"):
        add(
            "error",
            "ncr_closed_with_open_actions",
            "closed nonconformances still carrying open corrective actions",
            _count(
                conn,
                "SELECT COUNT(DISTINCT n.id) FROM quality_nonconformances n "
                "JOIN quality_corrective_actions a ON a.ncr_id = n.id "
                "WHERE n.status = 'closed' "
                "AND a.status IN ('open', 'in_progress', 'awaiting_verification')",
            ),
        )
        add(
            "error",
            "inspection_completed_missing_required_results",
            "completed inspections missing results for required checks",
            _count(
                conn,
                "SELECT COUNT(DISTINCT qi.id) FROM quality_inspections qi "
                "JOIN quality_checklist_items i ON i.checklist_id = qi.checklist_id "
                "AND i.required = 1 WHERE qi.status = 'completed' AND NOT EXISTS "
                "(SELECT 1 FROM quality_inspection_results r "
                "WHERE r.inspection_id = qi.id AND r.item_id = i.id)",
            ),
        )
        add(
            "warning",
            "inspection_overdue",
            "inspections scheduled before today and not completed",
            _count(
                conn,
                "SELECT COUNT(*) FROM quality_inspections "
                "WHERE status IN ('scheduled', 'in_progress') AND scheduled_for < ?",
                (today,),
            ),
        )
        add(
            "warning",
            "ncr_open_critical",
            "critical nonconformances still open",
            _count(
                conn,
                "SELECT COUNT(*) FROM quality_nonconformances "
                "WHERE severity = 'critical' AND status IN ('open', 'contained')",
            ),
        )
        add(
            "warning",
            "corrective_action_overdue",
            "corrective actions past their due date and not closed",
            _count(
                conn,
                "SELECT COUNT(*) FROM quality_corrective_actions "
                "WHERE status IN ('open', 'in_progress', 'awaiting_verification') "
                "AND due_date < ?",
                (today,),
            ),
        )

    if _table_exists(conn, "maintenance_equipment"):
        check(
            "warning",
            "maintenance_plan_overdue",
            "active maintenance plans past their due date",
            "SELECT COUNT(*) FROM maintenance_plans WHERE status = 'active' AND next_due_on < ?",
            (today,),
        )
        check(
            "warning",
            "work_order_overdue",
            "open work orders scheduled before today",
            "SELECT COUNT(*) FROM maintenance_work_orders "
            "WHERE status IN ('open', 'in_progress') "
            "AND scheduled_for != '' AND scheduled_for < ?",
            (today,),
        )
        check(
            "warning",
            "equipment_out_of_service",
            "equipment marked out of service",
            "SELECT COUNT(*) FROM maintenance_equipment WHERE status = 'out_of_service'",
        )
        add(
            "warning",
            "open_work_on_retired_equipment",
            "open work orders or active plans on retired equipment",
            _count(
                conn,
                "SELECT (SELECT COUNT(*) FROM maintenance_work_orders w "
                "JOIN maintenance_equipment e ON e.id = w.equipment_id "
                "WHERE e.status = 'retired' "
                "AND w.status IN ('open', 'in_progress')) + "
                "(SELECT COUNT(*) FROM maintenance_plans p "
                "JOIN maintenance_equipment e ON e.id = p.equipment_id "
                "WHERE e.status = 'retired' AND p.status = 'active')",
            ),
        )
        add(
            "warning",
            "downtime_open_stale",
            "downtime events open for more than 48 hours",
            _count(
                conn,
                "SELECT COUNT(*) FROM maintenance_downtime WHERE ended_at = '' AND started_at < ?",
                (cutoff_48h,),
            ),
        )

    if _table_exists(conn, "energy_meters"):
        cutoff_30d = format_ts(moment - timedelta(days=30))
        check(
            "warning",
            "active_meter_in_dead_scope",
            "active energy meters on a decommissioned chamber or closed site",
            "SELECT COUNT(*) FROM energy_meters m "
            "LEFT JOIN chambers ch ON ch.id = m.chamber_id "
            "LEFT JOIN sites s ON s.id = m.site_id WHERE m.status = 'active' "
            "AND (ch.status = 'decommissioned' OR s.status = 'closed')",
        )
        check(
            "warning",
            "energy_meter_reading_stale",
            "active energy meters with no reading in 30 days",
            "SELECT COUNT(*) FROM energy_meters m WHERE m.status = 'active' "
            "AND m.created_at < ? AND NOT EXISTS (SELECT 1 FROM "
            "energy_meter_readings r WHERE r.meter_id = m.id AND r.read_at >= ?)",
            (cutoff_30d, cutoff_30d),
        )
        check(
            "error",
            "energy_reading_not_monotonic",
            "normal meter readings below the previous dial reading",
            "SELECT COUNT(*) FROM energy_meter_readings r "
            "WHERE r.reading_kind = 'normal' AND EXISTS "
            "(SELECT 1 FROM energy_meter_readings p WHERE p.meter_id = r.meter_id "
            "AND p.read_at < r.read_at AND p.cumulative_milli_kwh > "
            "r.cumulative_milli_kwh AND NOT EXISTS "
            "(SELECT 1 FROM energy_meter_readings q WHERE q.meter_id = r.meter_id "
            "AND q.read_at > p.read_at AND q.read_at < r.read_at))",
        )
        check(
            "warning",
            "reading_after_meter_retired",
            "meter readings dated after the meter was retired",
            "SELECT COUNT(*) FROM energy_meter_readings r "
            "JOIN energy_meters m ON m.id = r.meter_id "
            "WHERE m.status = 'retired' AND m.retired_on != '' "
            "AND substr(r.read_at, 1, 10) > m.retired_on",
        )
        check(
            "warning",
            "no_energy_tariff_in_effect",
            "active energy meters but no tariff in effect today",
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM energy_meters "
            "WHERE status = 'active') AND NOT EXISTS (SELECT 1 FROM "
            "energy_tariffs WHERE effective_from <= ? "
            "AND (effective_to = '' OR effective_to >= ?)) THEN 1 ELSE 0 END",
            (today, today),
        )
    if _table_exists(conn, "customer_service_levels"):
        check(
            "warning",
            "service_level_for_closed_customer",
            "service levels configured for closed customers",
            "SELECT COUNT(*) FROM customer_service_levels s "
            "JOIN customers c ON c.id = s.customer_id WHERE c.status = 'closed'",
        )
