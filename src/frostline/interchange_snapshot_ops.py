"""Snapshot version 6 export queries: claims, waves, and recalls.

Split out of :mod:`frostline.interchange_snapshot` the same way the
import handlers split by domain. Every row is keyed by operator
codes, never internal ids. Damage events and orders are not snapshot
entities, so a claim line names its damage event operationally
(lot, location, quantity, reason, reporter, and report time) and a
wave member names its order by reference; import links them only
when those records already exist. A recall exposure carries its
order reference as data, exactly as the recall tables store it.
"""

from __future__ import annotations

OPS_SNAPSHOT_QUERIES: dict[str, str] = {
    "insurance_policies": (
        "SELECT code, insurer, coverage_kind, deductible_cents, "
        "limit_cents, valid_from, valid_to, status, note, created_at, "
        "cancelled_at FROM insurance_policies ORDER BY code"
    ),
    "insurance_claims": (
        "SELECT c.number, p.code AS policy_code, c.cause, c.status, "
        "c.incident_start_at, c.incident_end_at, c.description, "
        "c.deductible_cents, c.approved_cents, c.payout_cents, "
        "c.payout_date, c.payout_reference, c.decision_note, "
        "c.created_by, c.submitted_at, c.decided_at, c.paid_at, "
        "c.closed_at, c.created_at, c.updated_at "
        "FROM insurance_claims c "
        "JOIN insurance_policies p ON p.id = c.policy_id "
        "ORDER BY c.number"
    ),
    "insurance_claim_lines": (
        "SELECT c.number AS claim_number, "
        "COALESCE(ec.code, '') AS event_customer_code, "
        "COALESCE(ep.sku, '') AS event_sku, "
        "COALESCE(el.lot_code, '') AS event_lot_code, "
        "COALESCE(loc.code, '') AS event_location_code, "
        "COALESCE(ev.qty_units, 0) AS event_qty_units, "
        "COALESCE(ev.reason, '') AS event_reason, "
        "COALESCE(ev.disposition, '') AS event_disposition, "
        "COALESCE(ev.status, '') AS event_status, "
        "COALESCE(ev.reported_by, '') AS event_reported_by, "
        "COALESCE(ev.reported_at, '') AS event_reported_at, "
        "COALESCE(lc.code, '') AS customer_code, "
        "COALESCE(lp.sku, '') AS sku, "
        "COALESCE(lo.lot_code, '') AS lot_code, "
        "ln.qty_units, ln.unit_value_cents, ln.note "
        "FROM insurance_claim_lines ln "
        "JOIN insurance_claims c ON c.id = ln.claim_id "
        "LEFT JOIN damage_events ev ON ev.id = ln.damage_event_id "
        "LEFT JOIN lots el ON el.id = ev.lot_id "
        "LEFT JOIN products ep ON ep.id = el.product_id "
        "LEFT JOIN customers ec ON ec.id = ep.customer_id "
        "LEFT JOIN locations loc ON loc.id = ev.location_id "
        "LEFT JOIN lots lo ON lo.id = ln.lot_id "
        "LEFT JOIN products lp ON lp.id = lo.product_id "
        "LEFT JOIN customers lc ON lc.id = lp.customer_id "
        "ORDER BY c.number, COALESCE(lc.code, ''), COALESCE(lp.sku, ''), "
        "COALESCE(lo.lot_code, ''), COALESCE(loc.code, ''), "
        "COALESCE(ev.reported_at, ''), ln.qty_units, "
        "ln.unit_value_cents, ln.note"
    ),
    "insurance_claim_evidence": (
        "SELECT c.number AS claim_number, e.kind, e.reference, "
        "COALESCE(se.code, '') AS excursion_sensor_code, "
        "COALESCE(ex.started_at, '') AS excursion_started_at, "
        "e.note, e.created_at "
        "FROM insurance_claim_evidence e "
        "JOIN insurance_claims c ON c.id = e.claim_id "
        "LEFT JOIN excursions ex ON ex.id = e.excursion_id "
        "LEFT JOIN sensors se ON se.id = ex.sensor_id "
        "ORDER BY c.number, e.kind, e.reference"
    ),
    "picking_waves": (
        "SELECT number, status, zone, chamber_code, note, "
        "labour_task_number, created_at, released_at, completed_at, "
        "cancelled_at, cancel_reason FROM picking_waves ORDER BY number"
    ),
    "wave_orders": (
        "SELECT w.number AS wave_number, o.reference AS order_reference, "
        "wo.status, wo.failure_reason, wo.added_at, wo.reserved_at, "
        "wo.removed_at, wo.remove_reason "
        "FROM wave_orders wo "
        "JOIN picking_waves w ON w.id = wo.wave_id "
        "JOIN orders o ON o.id = wo.order_id "
        "ORDER BY w.number, wo.added_at, o.reference"
    ),
    "recalls": (
        "SELECT r.number, c.code AS customer_code, p.sku, r.status, "
        "r.severity, r.reason, r.scope_lot_codes, "
        "r.scope_expiry_from, r.scope_expiry_to, "
        "r.scope_received_from, r.scope_received_to, "
        "r.write_off_reason, r.note, r.opened_at, r.contained_at, "
        "r.closed_at, r.cancelled_at, r.created_at, r.updated_at "
        "FROM recalls r "
        "JOIN products p ON p.id = r.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "ORDER BY r.number"
    ),
    "recall_lots": (
        "SELECT r.number AS recall_number, c.code AS customer_code, "
        "p.sku, rl.lot_code, rl.lot_status_at_open, "
        "rl.on_hand_units_at_open, rl.shipped_units_at_open, "
        "rl.containment, rl.containment_note, rl.contained_at "
        "FROM recall_lots rl "
        "JOIN recalls r ON r.id = rl.recall_id "
        "JOIN lots lo ON lo.id = rl.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers c ON c.id = p.customer_id "
        "ORDER BY r.number, rl.lot_code"
    ),
    "recall_exposures": (
        "SELECT r.number AS recall_number, c.code AS customer_code, "
        "e.order_reference, lc.code AS lot_customer_code, "
        "p.sku AS lot_sku, lo.lot_code, e.shipped_units, "
        "e.returned_units, e.destroyed_units, e.written_off_units, "
        "e.notified_at, e.note "
        "FROM recall_exposures e "
        "JOIN recalls r ON r.id = e.recall_id "
        "JOIN customers c ON c.id = e.customer_id "
        "JOIN lots lo ON lo.id = e.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers lc ON lc.id = p.customer_id "
        "ORDER BY r.number, c.code, e.order_reference, lo.lot_code"
    ),
    "recall_recoveries": (
        "SELECT r.number AS recall_number, c.code AS customer_code, "
        "e.order_reference, lc.code AS lot_customer_code, "
        "p.sku AS lot_sku, lo.lot_code, rec.kind, rec.qty_units, "
        "rec.reference, rec.reason, rec.recorded_by, rec.recorded_at "
        "FROM recall_recoveries rec "
        "JOIN recalls r ON r.id = rec.recall_id "
        "JOIN recall_exposures e ON e.id = rec.exposure_id "
        "JOIN customers c ON c.id = e.customer_id "
        "JOIN lots lo ON lo.id = e.lot_id "
        "JOIN products p ON p.id = lo.product_id "
        "JOIN customers lc ON lc.id = p.customer_id "
        "ORDER BY r.number, rec.recorded_at, c.code, "
        "e.order_reference, lo.lot_code, rec.kind, rec.qty_units, "
        "rec.reference, rec.reason, rec.recorded_by"
    ),
}

# Tables each version 6 section needs, its own first, including the
# joined tables its export query reads and import resolves through.
OPS_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "insurance_policies": ("insurance_policies",),
    "insurance_claims": ("insurance_claims", "insurance_policies"),
    "insurance_claim_lines": (
        "insurance_claim_lines",
        "insurance_claims",
        "damage_events",
        "lots",
        "products",
        "customers",
        "locations",
    ),
    "insurance_claim_evidence": (
        "insurance_claim_evidence",
        "insurance_claims",
        "excursions",
        "sensors",
    ),
    "picking_waves": ("picking_waves",),
    "wave_orders": ("wave_orders", "picking_waves", "orders"),
    "recalls": ("recalls", "products", "customers"),
    "recall_lots": ("recall_lots", "recalls", "lots", "products", "customers"),
    "recall_exposures": (
        "recall_exposures",
        "recalls",
        "customers",
        "lots",
        "products",
    ),
    "recall_recoveries": (
        "recall_recoveries",
        "recalls",
        "recall_exposures",
        "customers",
        "lots",
        "products",
    ),
}
