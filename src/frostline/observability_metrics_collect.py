"""Warehouse KPI metric collection from the current database state."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from frostline.chambers_common import CHAMBER_STATUSES
from frostline.chambers_common import SEVERITIES as EXCURSION_SEVERITIES
from frostline.inventory_common import MOVEMENT_KINDS
from frostline.orders_common import ORDER_STATUSES
from frostline.timeutil import format_date, format_ts, utcnow


def collect_metrics(conn: sqlite3.Connection, *, now: datetime | None = None) -> list[Metric]:
    """Snapshot every KPI family from the current database state."""
    moment = now or utcnow()
    today = moment.date()
    metrics: list[Metric] = []

    def add_gauge(name: str, help_text: str, value: float) -> None:
        metrics.append(_gauge(name, help_text, value))

    def add_scalar(name: str, help_text: str, sql: str, params: tuple[object, ...] = ()) -> None:
        metrics.append(_scalar_metric(conn, name, help_text, sql, params))

    def add_label(  # noqa: PLR0917 - mirrors _label_metric's shape
        name: str,
        help_text: str,
        sql: str,
        label: str,
        values: tuple[str, ...],
        params: tuple[object, ...] = (),
    ) -> None:
        metrics.append(_label_metric(conn, name, help_text, sql, label, values, params))

    on_hand = _scalar(conn, "SELECT COALESCE(SUM(qty_units), 0) FROM stock")
    reserved = _scalar(conn, "SELECT COALESCE(SUM(reserved_units), 0) FROM stock")
    add_gauge(
        "frostline_stock_units_on_hand",
        "Units physically stored across all lots and locations.",
        on_hand,
    )
    add_gauge(
        "frostline_stock_units_reserved",
        "Units reserved against confirmed orders.",
        reserved,
    )
    add_gauge(
        "frostline_stock_units_available",
        "Units on hand minus units reserved.",
        on_hand - reserved,
    )

    capacity = _scalar(
        conn,
        "SELECT COALESCE(SUM(capacity_units), 0) FROM locations "
        "WHERE capacity_units > 0 AND status = 'active'",
    )
    occupied = _scalar(
        conn,
        "SELECT COALESCE(SUM(s.qty_units), 0) FROM stock s "
        "JOIN locations l ON l.id = s.location_id "
        "WHERE l.capacity_units > 0 AND l.status = 'active'",
    )
    add_gauge(
        "frostline_location_capacity_units",
        "Rated capacity of active locations (uncapacitated bulk excluded).",
        capacity,
    )
    add_gauge(
        "frostline_location_occupied_units",
        "Units stored in rated active locations.",
        occupied,
    )
    add_gauge(
        "frostline_occupancy_percent",
        "Occupied share of rated capacity, 0-100 (0 when nothing is rated).",
        round(100.0 * occupied / capacity, 2) if capacity else 0.0,
    )

    add_label(
        "frostline_open_excursions",
        "Unresolved temperature excursions by severity.",
        "SELECT severity, COUNT(*) FROM excursions "
        "WHERE status IN ('open', 'acknowledged') GROUP BY severity",
        "severity",
        EXCURSION_SEVERITIES,
    )
    add_label(
        "frostline_chambers",
        "Chambers by status.",
        "SELECT status, COUNT(*) FROM chambers GROUP BY status",
        "status",
        CHAMBER_STATUSES,
    )
    add_label(
        "frostline_orders",
        "Orders by status.",
        "SELECT status, COUNT(*) FROM orders GROUP BY status",
        "status",
        ORDER_STATUSES,
    )

    add_scalar(
        "frostline_receipts_expected_today",
        "Receipts expected today that have not completed or cancelled.",
        "SELECT COUNT(*) FROM receipts WHERE substr(expected_at, 1, 10) = ? "
        "AND status IN ('expected', 'arrived', 'receiving')",
        (format_date(today),),
    )
    add_scalar(
        "frostline_receipts_arrived_today",
        "Receipts whose truck arrived today (UTC).",
        "SELECT COUNT(*) FROM receipts WHERE substr(arrived_at, 1, 10) = ?",
        (format_date(today),),
    )

    add_scalar(
        "frostline_unpaid_invoice_cents",
        "Outstanding balance on issued and overdue invoices, in cents.",
        "SELECT COALESCE(SUM(total_cents - paid_cents), 0) FROM invoices "
        "WHERE status IN ('issued', 'overdue')",
    )
    overdue_filter = (
        "paid_cents < total_cents AND (status = 'overdue' OR "
        "(status = 'issued' AND due_at != '' AND substr(due_at, 1, 10) < ?))"
    )
    add_scalar(
        "frostline_overdue_invoice_cents",
        "Overdue unpaid balance, in cents.",
        f"SELECT COALESCE(SUM(total_cents - paid_cents), 0) "  # noqa: S608
        f"FROM invoices WHERE {overdue_filter}",
        (format_date(today),),
    )
    add_scalar(
        "frostline_overdue_invoices",
        "Invoices overdue and unpaid.",
        f"SELECT COUNT(*) FROM invoices WHERE {overdue_filter}",  # noqa: S608
        (format_date(today),),
    )

    expiring: list[Sample] = []
    for window_days in (7, 30):
        horizon = format_date(today + timedelta(days=window_days))
        expiring.append(
            Sample(
                {"window": f"{window_days}d"},
                _scalar(
                    conn,
                    "SELECT COUNT(DISTINCT lo.id) FROM lots lo "
                    "JOIN stock s ON s.lot_id = lo.id AND s.qty_units > 0 "
                    "WHERE lo.status IN ('available', 'quarantine') "
                    "AND lo.expiry_date != '' AND lo.expiry_date >= ? "
                    "AND lo.expiry_date <= ?",
                    (format_date(today), horizon),
                ),
            )
        )
    metrics.append(
        Metric(
            "frostline_lots_expiring",
            "Stocked lots expiring within the window (inclusive).",
            expiring,
        )
    )

    cutoff = format_ts(moment - timedelta(hours=24))
    add_label(
        "frostline_movements_last_24h",
        "Movement ledger rows written in the last 24 hours, by kind.",
        "SELECT kind, COUNT(*) FROM movements WHERE created_at >= ? GROUP BY kind",
        "kind",
        MOVEMENT_KINDS,
        (cutoff,),
    )
    return metrics


# Metric types and gauge builders live in
# ``observability_metrics_common`` (split for size); re-exported
# here so callers see one collection module.
from frostline.observability_metrics_common import Metric as Metric  # noqa: E402, PLC0414
from frostline.observability_metrics_common import Sample as Sample  # noqa: E402, PLC0414
from frostline.observability_metrics_common import _by_label as _by_label  # noqa: E402, PLC0414
from frostline.observability_metrics_common import _gauge as _gauge  # noqa: E402, PLC0414
from frostline.observability_metrics_common import (  # noqa: E402
    _label_metric as _label_metric,  # noqa: PLC0414
)
from frostline.observability_metrics_common import _scalar as _scalar  # noqa: E402, PLC0414
from frostline.observability_metrics_common import (  # noqa: E402
    _scalar_metric as _scalar_metric,  # noqa: PLC0414
)
