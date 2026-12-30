"""JSON snapshot export keyed by operator codes; latest version (44) site holds."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from frostline import audit
from frostline import interchange_snapshot_ops9 as _ops9
from frostline import interchange_snapshot_ops16 as _ops16
from frostline.interchange_snapshot_commercial import (
    COMMERCIAL_ENTITY_TABLES,
    COMMERCIAL_SNAPSHOT_QUERIES,
)
from frostline.interchange_snapshot_ops import OPS_ENTITY_TABLES, OPS_SNAPSHOT_QUERIES
from frostline.interchange_snapshot_ops3 import (
    OPS3_ENTITY_TABLES,
    OPS3_SNAPSHOT_QUERIES,
    OPS4_ENTITY_TABLES,
    OPS4_SNAPSHOT_QUERIES,
)
from frostline.interchange_snapshot_ops5 import (
    OPS5_ENTITY_TABLES,
    OPS5_SNAPSHOT_QUERIES,
    OPS6_ENTITY_TABLES,
    OPS6_SNAPSHOT_QUERIES,
)
from frostline.interchange_snapshot_ops7 import (
    OPS7_ENTITY_TABLES,
    OPS7_SNAPSHOT_QUERIES,
    OPS8_ENTITY_TABLES,
    OPS8_SNAPSHOT_QUERIES,
)
from frostline.render import row_to_dict
from frostline.timeutil import now_ts

SNAPSHOT_FORMAT = "frostline-snapshot"
SNAPSHOT_SCHEMA_VERSION = 44
SNAPSHOT_MIN_SCHEMA_VERSION = 1
CONFLICT_POLICIES = ("skip", "update", "fail")

# Code-keyed rows in deterministic (import dependency) order.
_SNAPSHOT_QUERIES: dict[str, str] = {
    "sites": (
        "SELECT code, name, timezone, city, country, status, created_at FROM sites ORDER BY code"
    ),
    "chambers": (
        "SELECT ch.code, ch.name, ch.kind, ch.temp_min_milli, ch.temp_max_milli, "
        "ch.target_milli, ch.severity_minor_limit_milli, "
        "ch.severity_major_limit_milli, ch.severity_sustained_minutes, "
        "ch.status, COALESCE(s.code, '') AS site_code, ch.created_at "
        "FROM chambers ch LEFT JOIN sites s ON s.id = ch.site_id ORDER BY ch.code"
    ),
    "sensors": (
        "SELECT se.code, ch.code AS chamber_code, se.name, se.installed_at, "
        "se.last_calibrated_at, se.calibration_due_at, se.status, se.created_at "
        "FROM sensors se JOIN chambers ch ON ch.id = se.chamber_id ORDER BY se.code"
    ),
    "excursions": (
        "SELECT ch.code AS chamber_code, se.code AS sensor_code, ex.started_at, "
        "ex.ended_at, ex.peak_milli, ex.direction, ex.severity, ex.status, "
        "ex.acknowledged_by, ex.acknowledged_at, ex.resolved_by, ex.resolution_note "
        "FROM excursions ex JOIN chambers ch ON ch.id = ex.chamber_id "
        "JOIN sensors se ON se.id = ex.sensor_id ORDER BY se.code, ex.started_at"
    ),
    "locations": (
        "SELECT l.code, ch.code AS chamber_code, l.aisle, l.rack, l.level, "
        "l.position, l.kind, l.capacity_units, l.status, l.created_at "
        "FROM locations l JOIN chambers ch ON ch.id = l.chamber_id ORDER BY l.code"
    ),
    "customers": (
        "SELECT code, name, email, phone, billing_terms_days, credit_limit_cents, "
        "status, created_at FROM customers ORDER BY code"
    ),
    "products": (
        "SELECT c.code AS customer_code, p.sku, p.name, p.unit, p.temp_class, "
        "p.allowed_chamber_kinds, p.shelf_life_days, p.weight_grams, p.status, "
        "p.created_at "
        "FROM products p JOIN customers c ON c.id = p.customer_id ORDER BY c.code, p.sku"
    ),
    "lots": (
        "SELECT c.code AS customer_code, p.sku, lo.lot_code, lo.expiry_date, "
        "lo.received_at, lo.status, lo.created_at FROM lots lo "
        "JOIN products p ON p.id = lo.product_id JOIN customers c ON c.id = p.customer_id "
        "ORDER BY c.code, p.sku, lo.lot_code"
    ),
    "stock": (
        "SELECT c.code AS customer_code, p.sku, lo.lot_code, l.code AS location_code, "
        "s.qty_units, s.reserved_units, s.updated_at FROM stock s "
        "JOIN lots lo ON lo.id = s.lot_id JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id JOIN locations l ON l.id = s.location_id "
        "ORDER BY c.code, p.sku, lo.lot_code, l.code"
    ),
    "site_transfers": (
        "SELECT t.reference, fs.code AS from_site_code, ts.code AS to_site_code, "
        "t.status, t.carrier, t.note, t.created_at, t.dispatched_at, t.closed_at "
        "FROM site_transfers t JOIN sites fs ON fs.id = t.from_site_id "
        "JOIN sites ts ON ts.id = t.to_site_id ORDER BY t.reference"
    ),
    "site_transfer_lines": (
        "SELECT t.reference AS transfer_reference, c.code AS customer_code, p.sku, "
        "lo.lot_code, fl.code AS from_location_code, tl.code AS to_location_code, "
        "ln.qty_planned, ln.qty_dispatched, ln.qty_received, ln.qty_damaged, ln.qty_short "
        "FROM site_transfer_lines ln JOIN site_transfers t ON t.id = ln.transfer_id "
        "JOIN lots lo ON lo.id = ln.lot_id JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN locations fl ON fl.id = ln.from_location_id "
        "JOIN locations tl ON tl.id = ln.to_location_id "
        "ORDER BY t.reference, c.code, p.sku, lo.lot_code, fl.code, tl.code"
    ),
    "quality_checklists": (
        "SELECT code, name, description, status, created_at FROM quality_checklists ORDER BY code"
    ),
    "quality_checklist_items": (
        "SELECT qc.code AS checklist_code, i.position, i.prompt, i.check_type, "
        "i.min_milli, i.max_milli, i.unit, i.severity_on_fail, i.required, i.created_at "
        "FROM quality_checklist_items i JOIN quality_checklists qc ON qc.id = i.checklist_id "
        "ORDER BY qc.code, i.position"
    ),
    "quality_inspections": (
        "SELECT qc.code AS checklist_code, COALESCE(ch.code, '') AS chamber_code, "
        "qi.area, qi.scheduled_for, qi.status, qi.assigned_to, qi.started_at, "
        "qi.completed_at, qi.completed_by, qi.result, qi.note, qi.created_at "
        "FROM quality_inspections qi "
        "JOIN quality_checklists qc ON qc.id = qi.checklist_id "
        "LEFT JOIN chambers ch ON ch.id = qi.chamber_id "
        "ORDER BY qc.code, qi.scheduled_for, qi.created_at"
    ),
    "quality_inspection_results": (
        "SELECT qc.code AS inspection_checklist_code, "
        "COALESCE(ich.code, '') AS inspection_chamber_code, "
        "qi.area AS inspection_area, "
        "qi.scheduled_for AS inspection_scheduled_for, "
        "qi.created_at AS inspection_created_at, "
        "i.position AS item_position, r.outcome, r.measured_milli, r.observed, "
        "COALESCE(cu.code, '') AS customer_code, COALESCE(p.sku, '') AS sku, "
        "COALESCE(lo.lot_code, '') AS lot_code, "
        "COALESCE(es.code, '') AS excursion_sensor_code, "
        "COALESCE(ex.started_at, '') AS excursion_started_at, "
        "r.note, r.recorded_by, r.recorded_at "
        "FROM quality_inspection_results r "
        "JOIN quality_inspections qi ON qi.id = r.inspection_id "
        "JOIN quality_checklists qc ON qc.id = qi.checklist_id "
        "LEFT JOIN chambers ich ON ich.id = qi.chamber_id "
        "JOIN quality_checklist_items i ON i.id = r.item_id "
        "LEFT JOIN lots lo ON lo.id = r.lot_id "
        "LEFT JOIN products p ON p.id = lo.product_id "
        "LEFT JOIN customers cu ON cu.id = p.customer_id "
        "LEFT JOIN excursions ex ON ex.id = r.excursion_id "
        "LEFT JOIN sensors es ON es.id = ex.sensor_id "
        "ORDER BY qc.code, qi.scheduled_for, qi.created_at, i.position"
    ),
    "quality_nonconformances": (
        "SELECT n.number, n.source, "
        "COALESCE(qc.code, '') AS inspection_checklist_code, "
        "COALESCE(ich.code, '') AS inspection_chamber_code, "
        "COALESCE(qi.area, '') AS inspection_area, "
        "COALESCE(qi.scheduled_for, '') AS inspection_scheduled_for, "
        "COALESCE(qi.created_at, '') AS inspection_created_at, "
        "COALESCE(i.position, 0) AS result_item_position, "
        "COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(cu.code, '') AS customer_code, COALESCE(p.sku, '') AS sku, "
        "COALESCE(lo.lot_code, '') AS lot_code, "
        "COALESCE(es.code, '') AS excursion_sensor_code, "
        "COALESCE(ex.started_at, '') AS excursion_started_at, "
        "n.severity, n.status, n.title, n.description, n.raised_by, n.raised_at, "
        "n.containment_note, n.closed_at, n.closed_by, n.closure_note, n.created_at "
        "FROM quality_nonconformances n "
        "LEFT JOIN quality_inspections qi ON qi.id = n.inspection_id "
        "LEFT JOIN quality_checklists qc ON qc.id = qi.checklist_id "
        "LEFT JOIN chambers ich ON ich.id = qi.chamber_id "
        "LEFT JOIN quality_inspection_results r ON r.id = n.result_id "
        "LEFT JOIN quality_checklist_items i ON i.id = r.item_id "
        "LEFT JOIN chambers ch ON ch.id = n.chamber_id "
        "LEFT JOIN lots lo ON lo.id = n.lot_id "
        "LEFT JOIN products p ON p.id = lo.product_id "
        "LEFT JOIN customers cu ON cu.id = p.customer_id "
        "LEFT JOIN excursions ex ON ex.id = n.excursion_id "
        "LEFT JOIN sensors es ON es.id = ex.sensor_id "
        "ORDER BY n.number"
    ),
    "quality_corrective_actions": (
        "SELECT n.number AS ncr_number, a.title, a.owner, a.due_date, a.status, "
        "a.completed_at, a.completed_by, a.completion_note, a.verified_at, "
        "a.verified_by, a.verification_note, a.created_at "
        "FROM quality_corrective_actions a "
        "JOIN quality_nonconformances n ON n.id = a.ncr_id "
        "ORDER BY n.number, a.created_at, a.title"
    ),
    "maintenance_equipment": (
        "SELECT e.code, e.name, e.kind, COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(s.code, '') AS site_code, e.status, e.manufacturer, e.model, "
        "e.serial_number, e.installed_on, e.warranty_until, e.note, e.created_at "
        "FROM maintenance_equipment e "
        "LEFT JOIN chambers ch ON ch.id = e.chamber_id "
        "LEFT JOIN sites s ON s.id = e.site_id ORDER BY e.code"
    ),
    "maintenance_plans": (
        "SELECT p.code, e.code AS equipment_code, p.title, p.interval_days, "
        "p.checklist, p.status, p.last_done_on, p.next_due_on, p.created_at "
        "FROM maintenance_plans p "
        "JOIN maintenance_equipment e ON e.id = p.equipment_id ORDER BY p.code"
    ),
    "maintenance_work_orders": (
        "SELECT w.number, COALESCE(e.code, '') AS equipment_code, "
        "COALESCE(p.code, '') AS plan_code, COALESCE(ch.code, '') AS chamber_code, "
        "w.title, w.description, w.priority, w.status, w.assignee, w.scheduled_for, "
        "w.started_at, w.completed_at, w.completed_by, w.cost_cents, "
        "w.downtime_minutes, w.resolution_note, w.created_at "
        "FROM maintenance_work_orders w "
        "LEFT JOIN maintenance_equipment e ON e.id = w.equipment_id "
        "LEFT JOIN maintenance_plans p ON p.id = w.plan_id "
        "LEFT JOIN chambers ch ON ch.id = w.chamber_id ORDER BY w.number"
    ),
    "maintenance_calibrations": (
        "SELECT se.code AS sensor_code, c.calibrated_at, c.due_at, c.calibrated_by, "
        "c.certificate_ref, c.note, c.created_at "
        "FROM maintenance_calibrations c JOIN sensors se ON se.id = c.sensor_id "
        "ORDER BY se.code, c.calibrated_at, c.certificate_ref"
    ),
    "maintenance_downtime": (
        "SELECT COALESCE(e.code, '') AS equipment_code, "
        "COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(w.number, '') AS work_order_number, d.started_at, d.ended_at, "
        "d.reason, d.reported_by, d.created_at "
        "FROM maintenance_downtime d "
        "LEFT JOIN maintenance_equipment e ON e.id = d.equipment_id "
        "LEFT JOIN chambers ch ON ch.id = d.chamber_id "
        "LEFT JOIN maintenance_work_orders w ON w.id = d.work_order_id "
        "ORDER BY d.started_at, d.created_at, d.reason"
    ),
    "energy_meters": (
        "SELECT m.code, m.name, COALESCE(ch.code, '') AS chamber_code, "
        "COALESCE(s.code, '') AS site_code, m.status, m.serial_number, "
        "m.installed_on, m.retired_on, m.note, m.created_at "
        "FROM energy_meters m "
        "LEFT JOIN chambers ch ON ch.id = m.chamber_id "
        "LEFT JOIN sites s ON s.id = m.site_id ORDER BY m.code"
    ),
    "energy_meter_readings": (
        "SELECT m.code AS meter_code, r.read_at, r.cumulative_milli_kwh, "
        "r.reading_kind, r.note, r.actor, r.created_at "
        "FROM energy_meter_readings r "
        "JOIN energy_meters m ON m.id = r.meter_id "
        "ORDER BY m.code, r.read_at"
    ),
    "energy_tariffs": (
        "SELECT code, name, cents_per_kwh, effective_from, effective_to, "
        "note, created_at FROM energy_tariffs ORDER BY code"
    ),
    "customer_service_levels": (
        "SELECT c.code AS customer_code, s.dispatch_lead_hours, "
        "s.otif_target_bp, s.excursion_tolerance_minutes, s.effective_from, "
        "s.note, s.created_at, s.updated_at "
        "FROM customer_service_levels s "
        "JOIN customers c ON c.id = s.customer_id ORDER BY c.code"
    ),
    "return_authorizations": (
        "SELECT r.number, c.code AS customer_code, "
        "COALESCE(o.reference, '') AS order_reference, r.status, r.reason, "
        "r.restock_fee_bp, r.suggested_credit_cents, r.credit_note_number, "
        "r.note, r.authorized_at, r.received_at, r.inspected_at, "
        "r.closed_at, r.cancelled_at, r.created_at, r.updated_at "
        "FROM return_authorizations r "
        "JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN orders o ON o.id = r.order_id ORDER BY r.number"
    ),
    "return_lines": (
        "SELECT r.number AS return_number, c.code AS customer_code, p.sku, "
        "ln.expected_qty, ln.received_qty, ln.restocked_qty, "
        "ln.quarantined_qty, ln.disposed_qty, ln.unit_value_cents, "
        "COALESCE(lot.lot_code, '') AS lot_code, "
        "COALESCE(rst.lot_code, '') AS restock_lot_code, "
        "COALESCE(loc.code, '') AS location_code, ln.expiry_date, "
        "ln.disposition_note FROM return_lines ln "
        "JOIN return_authorizations r ON r.id = ln.return_id "
        "JOIN products p ON p.id = ln.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "LEFT JOIN lots lot ON lot.id = ln.lot_id "
        "LEFT JOIN lots rst ON rst.id = ln.restock_lot_id "
        "LEFT JOIN locations loc ON loc.id = ln.location_id "
        "ORDER BY r.number, p.sku"
    ),
    "pallet_types": (
        "SELECT code, name, deposit_cents, exchangeable, status, note, "
        "created_at, retired_at FROM pallet_types ORDER BY code"
    ),
    "pallet_movements": (
        "SELECT pt.code AS pallet_type_code, m.kind, m.qty, "
        "COALESCE(c.code, '') AS customer_code, m.reference_kind, "
        "m.reference_code, m.reason, m.note, m.actor, m.occurred_at, "
        "m.created_at "
        "FROM pallet_movements m "
        "JOIN pallet_types pt ON pt.id = m.pallet_type_id "
        "LEFT JOIN customers c ON c.id = m.customer_id "
        "ORDER BY pt.code, m.occurred_at, m.kind, m.qty, "
        "COALESCE(c.code, ''), m.reference_kind, m.reference_code, "
        "m.reason, m.note, m.actor, m.created_at"
    ),
    "tempering_chamber_limits": (
        "SELECT ch.code AS chamber_code, lim.max_concurrent_jobs, "
        "lim.updated_by, lim.updated_at "
        "FROM tempering_chamber_limits lim "
        "JOIN chambers ch ON ch.id = lim.chamber_id ORDER BY ch.code"
    ),
    "tempering_jobs": (
        "SELECT j.number, j.kind, ch.code AS chamber_code, "
        "cu.code AS customer_code, j.status, j.target_core_milli, "
        "j.tolerance_milli, j.planned_minutes, "
        "j.rate_cents_per_unit_hour, j.scheduled_start_at, "
        "j.scheduled_end_at, j.started_at, j.finished_at, "
        "j.achieved_core_milli, j.charge_cents, j.failure_reason, "
        "j.note, j.created_by, j.created_at "
        "FROM tempering_jobs j "
        "JOIN chambers ch ON ch.id = j.chamber_id "
        "JOIN customers cu ON cu.id = j.customer_id ORDER BY j.number"
    ),
    "tempering_job_lines": (
        "SELECT j.number AS job_number, cu.code AS customer_code, p.sku, "
        "lo.lot_code, ln.units, ln.quality_hold, ln.lot_quarantined "
        "FROM tempering_job_lines ln "
        "JOIN tempering_jobs j ON j.id = ln.job_id "
        "JOIN lots lo ON lo.id = ln.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers cu ON cu.id = p.customer_id "
        "ORDER BY j.number, cu.code, p.sku, lo.lot_code"
    ),
    "labour_workers": (
        "SELECT code, name, role, hourly_rate_cents, status, note, "
        "created_at, status_changed_at FROM labour_workers ORDER BY code"
    ),
    "labour_shifts": (
        "SELECT w.code AS worker_code, s.starts_at, s.ends_at, "
        "s.break_minutes, s.standard_minutes, s.overtime_multiplier_bps, "
        "s.hourly_rate_cents, s.note, s.created_at "
        "FROM labour_shifts s "
        "JOIN labour_workers w ON w.id = s.worker_id "
        "ORDER BY w.code, s.starts_at"
    ),
    "labour_tasks": (
        "SELECT t.number, t.kind, t.title, t.reference_kind, "
        "t.reference_code, t.planned_minutes, t.priority, t.status, "
        "COALESCE(w.code, '') AS worker_code, "
        "COALESCE(sw.code, '') AS shift_worker_code, "
        "COALESCE(sh.starts_at, '') AS shift_starts_at, "
        "t.window_start, t.window_end, t.started_at, t.completed_at, "
        "t.actual_minutes, t.note, t.created_at "
        "FROM labour_tasks t "
        "LEFT JOIN labour_workers w ON w.id = t.worker_id "
        "LEFT JOIN labour_shifts sh ON sh.id = t.shift_id "
        "LEFT JOIN labour_workers sw ON sw.id = sh.worker_id "
        "ORDER BY t.number"
    ),
    "dock_doors": (
        "SELECT d.code, d.name, COALESCE(s.code, '') AS site_code, "
        "d.kind, d.status, d.note, d.created_at, d.retired_at "
        "FROM dock_doors d LEFT JOIN sites s ON s.id = d.site_id "
        "ORDER BY d.code"
    ),
    "dock_carriers": (
        "SELECT code, name, contact_name, contact_email, contact_phone, "
        "status, note, created_at, closed_at "
        "FROM dock_carriers ORDER BY code"
    ),
    "dock_appointments": (
        "SELECT a.number, d.code AS door_code, c.code AS carrier_code, "
        "a.kind, a.status, a.window_start, a.window_end, "
        "a.reference_kind, a.reference_code, "
        "a.detention_rate_cents_per_minute, a.arrived_at, "
        "a.loading_started_at, a.departed_at, a.closed_at, a.note, "
        "a.created_at "
        "FROM dock_appointments a "
        "JOIN dock_doors d ON d.id = a.door_id "
        "JOIN dock_carriers c ON c.id = a.carrier_id "
        "ORDER BY a.number"
    ),
    # Billed order: a released link lands before its replacement.
    "tempering_job_billing": (
        "SELECT j.number AS job_number, i.number AS invoice_number, "
        "b.charge_cents, b.billed_at, b.billed_by, b.released_at, "
        "b.released_by, b.release_reason "
        "FROM tempering_job_billing b "
        "JOIN tempering_jobs j ON j.id = b.job_id "
        "JOIN invoices i ON i.id = b.invoice_id "
        "ORDER BY j.number, b.billed_at, i.number"
    ),
}

_SECTIONS = (
    (OPS_SNAPSHOT_QUERIES, OPS_ENTITY_TABLES),
    (COMMERCIAL_SNAPSHOT_QUERIES, COMMERCIAL_ENTITY_TABLES),
    (OPS3_SNAPSHOT_QUERIES, OPS3_ENTITY_TABLES),
    (OPS4_SNAPSHOT_QUERIES, OPS4_ENTITY_TABLES),
    (OPS5_SNAPSHOT_QUERIES, OPS5_ENTITY_TABLES),
    (OPS6_SNAPSHOT_QUERIES, OPS6_ENTITY_TABLES),
    (OPS7_SNAPSHOT_QUERIES, OPS7_ENTITY_TABLES),
    (OPS8_SNAPSHOT_QUERIES, OPS8_ENTITY_TABLES),
    (_ops9.OPS9_SNAPSHOT_QUERIES, _ops9.OPS9_ENTITY_TABLES),
    (_ops9.OPS10_SNAPSHOT_QUERIES, _ops9.OPS10_ENTITY_TABLES),
    (_ops9.OPS11_SNAPSHOT_QUERIES, _ops9.OPS11_ENTITY_TABLES),
    (_ops9.OPS12_SNAPSHOT_QUERIES, _ops9.OPS12_ENTITY_TABLES),
    (_ops9.OPS13_SNAPSHOT_QUERIES, _ops9.OPS13_ENTITY_TABLES),
    (_ops9.OPS14_SNAPSHOT_QUERIES, _ops9.OPS14_ENTITY_TABLES),
    (_ops9.OPS15_SNAPSHOT_QUERIES, _ops9.OPS15_ENTITY_TABLES),
    (_ops16.OPS16_SNAPSHOT_QUERIES, _ops16.OPS16_ENTITY_TABLES),
    (_ops16.OPS17_SNAPSHOT_QUERIES, _ops16.OPS17_ENTITY_TABLES),
    (_ops16.OPS18_SNAPSHOT_QUERIES, _ops16.OPS18_ENTITY_TABLES),
    (_ops16.OPS19_SNAPSHOT_QUERIES, _ops16.OPS19_ENTITY_TABLES),
    (_ops16.OPS20_SNAPSHOT_QUERIES, _ops16.OPS20_ENTITY_TABLES),
    (_ops16.OPS21_SNAPSHOT_QUERIES, _ops16.OPS21_ENTITY_TABLES),
    (_ops16.OPS22_SNAPSHOT_QUERIES, _ops16.OPS22_ENTITY_TABLES),
    (_ops16.OPS23_SNAPSHOT_QUERIES, _ops16.OPS23_ENTITY_TABLES),
    (_ops16.OPS24_SNAPSHOT_QUERIES, _ops16.OPS24_ENTITY_TABLES),
    (_ops16.OPS25_SNAPSHOT_QUERIES, _ops16.OPS25_ENTITY_TABLES),
    (_ops16.OPS26_SNAPSHOT_QUERIES, _ops16.OPS26_ENTITY_TABLES),
    (_ops16.OPS27_SNAPSHOT_QUERIES, _ops16.OPS27_ENTITY_TABLES),
    (_ops16.OPS28_SNAPSHOT_QUERIES, _ops16.OPS28_ENTITY_TABLES),
    (_ops16.OPS29_SNAPSHOT_QUERIES, _ops16.OPS29_ENTITY_TABLES),
    (_ops16.OPS30_SNAPSHOT_QUERIES, _ops16.OPS30_ENTITY_TABLES),
    (_ops16.OPS31_SNAPSHOT_QUERIES, _ops16.OPS31_ENTITY_TABLES),
    (_ops16.OPS32_SNAPSHOT_QUERIES, _ops16.OPS32_ENTITY_TABLES),
    (_ops16.OPS33_SNAPSHOT_QUERIES, _ops16.OPS33_ENTITY_TABLES),
    (_ops16.OPS34_SNAPSHOT_QUERIES, _ops16.OPS34_ENTITY_TABLES),
    (_ops16.OPS35_SNAPSHOT_QUERIES, _ops16.OPS35_ENTITY_TABLES),
    (_ops16.OPS36_SNAPSHOT_QUERIES, _ops16.OPS36_ENTITY_TABLES),
    (_ops16.OPS37_SNAPSHOT_QUERIES, _ops16.OPS37_ENTITY_TABLES),
    (_ops16.OPS38_SNAPSHOT_QUERIES, _ops16.OPS38_ENTITY_TABLES),
    (_ops16.OPS39_SNAPSHOT_QUERIES, _ops16.OPS39_ENTITY_TABLES),
)
for _queries, _section_tables in _SECTIONS:
    _SNAPSHOT_QUERIES.update(_queries)

SNAPSHOT_ENTITIES = tuple(_SNAPSHOT_QUERIES)
ENTITY_TABLES: dict[str, tuple[str, ...]] = {entity: (entity,) for entity in SNAPSHOT_ENTITIES}
ENTITY_TABLES.update(
    {
        "labour_shifts": ("labour_shifts", "labour_workers"),
        "labour_tasks": ("labour_tasks", "labour_workers", "labour_shifts"),
        "dock_doors": ("dock_doors", "sites"),
        "dock_appointments": ("dock_appointments", "dock_doors", "dock_carriers"),
        "tempering_job_billing": ("tempering_job_billing", "tempering_jobs", "invoices"),
    }
)
for _queries, _section_tables in _SECTIONS:
    ENTITY_TABLES.update(_section_tables)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _chambers_has_site_id(conn: sqlite3.Connection) -> bool:
    return any(str(row[1]) == "site_id" for row in conn.execute("PRAGMA table_info(chambers)"))


def export_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """The full snapshot as a JSON-ready dict."""
    snapshot: dict[str, Any] = {
        "format": SNAPSHOT_FORMAT,
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "exported_at": now_ts(),
    }
    for entity, entity_query in _SNAPSHOT_QUERIES.items():
        query = entity_query
        if entity == "chambers" and not _chambers_has_site_id(conn):
            query = (
                "SELECT code, name, kind, temp_min_milli, temp_max_milli, target_milli, "
                "status, '' AS site_code, created_at FROM chambers ORDER BY code"
            )
        elif not all(_table_exists(conn, table) for table in ENTITY_TABLES[entity]):
            snapshot[entity] = []
            continue
        snapshot[entity] = [row_to_dict(row) for row in conn.execute(query)]
    snapshot["counts"] = {entity: len(snapshot[entity]) for entity in SNAPSHOT_ENTITIES}
    return snapshot


def export_snapshot_file(
    conn: sqlite3.Connection, path: str | Path, *, actor: str | None = None
) -> dict[str, Any]:
    """Write a snapshot JSON file and audit that data left the system."""
    snapshot = export_snapshot(conn)
    target = Path(path).expanduser()
    if str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with conn:
        audit.record(
            conn,
            actor=actor,
            action="export.snapshot",
            entity="snapshot",
            detail={"path": str(target), "counts": snapshot["counts"]},
        )
    return {
        "path": str(target),
        "counts": snapshot["counts"],
        "exported_at": snapshot["exported_at"],
    }
