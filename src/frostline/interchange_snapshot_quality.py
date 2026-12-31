"""Snapshot export queries for the quality family.

Split out of :mod:`frostline.interchange_snapshot`, which splices
these queries into its registry at the same position so entity
order does not move. Every row is keyed by operator codes, never
internal ids: checklists by code, items and inspections under
their checklist, results under their inspection and item,
nonconformances by number, and corrective actions under their
nonconformance.
"""

from __future__ import annotations

QUALITY_SNAPSHOT_QUERIES: dict[str, str] = {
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
}
