"""CSV exports for snapshot v28-v34 entities (ops23-ops29).

Seven thin per-version modules consolidated into one spec table:
chamber defrost schedules, calibration reminders, chamber energy
budgets, dock door maintenance windows, and the customer credit,
location quarantine, and supplier quality hold registers. Columns
reuse the snapshot queries verbatim, and the exported
``OPS23``-``OPS29`` names keep their original meaning and order for
:mod:`frostline.transfer_export`.
"""

from __future__ import annotations

from frostline.interchange_snapshot_ops16 import (
    OPS23_ENTITY_TABLES,
    OPS23_SNAPSHOT_QUERIES,
    OPS24_ENTITY_TABLES,
    OPS24_SNAPSHOT_QUERIES,
    OPS25_ENTITY_TABLES,
    OPS25_SNAPSHOT_QUERIES,
    OPS26_ENTITY_TABLES,
    OPS26_SNAPSHOT_QUERIES,
    OPS27_ENTITY_TABLES,
    OPS27_SNAPSHOT_QUERIES,
    OPS28_ENTITY_TABLES,
    OPS28_SNAPSHOT_QUERIES,
    OPS29_ENTITY_TABLES,
    OPS29_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_ops16_22 import _bind, _ExportSpec

_OPS23 = _ExportSpec(
    columns={
        "chamber_defrost_schedules": (
            "chamber_code weekday starts_at duration_minutes note enabled "
            "created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS23_SNAPSHOT_QUERIES,
    entity_tables=OPS23_ENTITY_TABLES,
)

_OPS24 = _ExportSpec(
    columns={
        "calibration_reminder_rules": (
            "sensor_type interval_days warn_before_days note enabled "
            "created_at created_by updated_at updated_by"
        ),
        "calibration_reminder_assignments": (
            "sensor_code sensor_type created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS24_SNAPSHOT_QUERIES,
    entity_tables=OPS24_ENTITY_TABLES,
)

_OPS25 = _ExportSpec(
    columns={
        "chamber_energy_budgets": (
            "chamber_code period_month budget_milli_kwh alert_percent note "
            "enabled created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS25_SNAPSHOT_QUERIES,
    entity_tables=OPS25_ENTITY_TABLES,
)

_OPS26 = _ExportSpec(
    columns={
        "dock_door_maintenance_windows": (
            "door_code starts_at ends_at work contractor work_order status "
            "created_at created_by updated_at updated_by closed_at closed_by"
        ),
    },
    snapshot_queries=OPS26_SNAPSHOT_QUERIES,
    entity_tables=OPS26_ENTITY_TABLES,
)

_OPS27 = _ExportSpec(
    columns={
        "customer_credit_holds": (
            "customer_code reason note exposure_cents status created_at "
            "created_by updated_at updated_by released_at released_by "
            "release_note"
        ),
    },
    snapshot_queries=OPS27_SNAPSHOT_QUERIES,
    entity_tables=OPS27_ENTITY_TABLES,
)

_OPS28 = _ExportSpec(
    columns={
        "location_quarantine_holds": (
            "location_code zone_kind reason note review_by status "
            "created_at created_by updated_at updated_by released_at "
            "released_by release_note"
        ),
    },
    snapshot_queries=OPS28_SNAPSHOT_QUERIES,
    entity_tables=OPS28_ENTITY_TABLES,
)

_OPS29 = _ExportSpec(
    columns={
        "supplier_quality_holds": (
            "supplier_code category severity reason note review_by status "
            "created_at created_by updated_at updated_by released_at "
            "released_by release_note"
        ),
    },
    snapshot_queries=OPS29_SNAPSHOT_QUERIES,
    entity_tables=OPS29_ENTITY_TABLES,
)

OPS23_EXPORT_QUERIES, OPS23_EXPORT_REQUIRED_TABLES = _bind(_OPS23)
OPS24_EXPORT_QUERIES, OPS24_EXPORT_REQUIRED_TABLES = _bind(_OPS24)
OPS25_EXPORT_QUERIES, OPS25_EXPORT_REQUIRED_TABLES = _bind(_OPS25)
OPS26_EXPORT_QUERIES, OPS26_EXPORT_REQUIRED_TABLES = _bind(_OPS26)
OPS27_EXPORT_QUERIES, OPS27_EXPORT_REQUIRED_TABLES = _bind(_OPS27)
OPS28_EXPORT_QUERIES, OPS28_EXPORT_REQUIRED_TABLES = _bind(_OPS28)
OPS29_EXPORT_QUERIES, OPS29_EXPORT_REQUIRED_TABLES = _bind(_OPS29)
