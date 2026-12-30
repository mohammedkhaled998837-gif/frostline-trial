"""Snapshot version 10 and 11 export queries.

Temperature mapping studies, placements, readings, and the sensor
calibration programme, purchasing (suppliers, purchase orders,
receipts, supplier invoices, payments), and cross-dock lanes,
flows, and flow allocations (version 10), then incidents with
their timeline and CAPA actions, customer onboarding templates,
cases, and documents, and transport routes, stops, and
temperature checks (version 11). Split out of
:mod:`frostline.interchange_snapshot_ops3` at the version seam so
no module grows unwieldy; rows are keyed by operator codes, never
internal ids.

Purchase receipts and supplier invoice lines carry their position
inside their order or invoice, since two deliveries (or two
freight lines) can otherwise be identical; the position is export
order, not an internal id, and a restore recreates the same
sequence. Receipts, orders, and allocations are not snapshot
entities: a cross-dock flow names its receipt, receipt line (by
product and lot code), target order, and lot operationally, and a
flow allocation names the allocation it created the same way,
linking only when those records already exist.
"""

from __future__ import annotations

# Position of each purchase receipt inside its order and of each
# supplier invoice line inside its invoice, shared by the parent
# and child queries so both sections agree which row is which.
_RECEIPT_POSITION = (
    "(SELECT COUNT(*) FROM purchase_receipts earlier "
    "WHERE earlier.purchase_order_id = r.purchase_order_id "
    "AND earlier.id < r.id) AS receipt_index"
)
_INVOICE_LINE_POSITION = (
    "(SELECT COUNT(*) FROM supplier_invoice_lines earlier "
    "WHERE earlier.supplier_invoice_id = il.supplier_invoice_id "
    "AND earlier.id < il.id) AS line_index"
)

OPS5_SNAPSHOT_QUERIES: dict[str, str] = {
    "mapping_studies": (
        "SELECT s.number, ch.code AS chamber_code, s.protocol, "
        "s.status, s.window_start, s.window_end, s.tolerance_milli, "
        "s.min_readings, s.verdict, s.started_at, s.completed_at, "
        "s.cancelled_at, s.note, s.created_at "
        "FROM mapping_studies s "
        "JOIN chambers ch ON ch.id = s.chamber_id ORDER BY s.number"
    ),
    "mapping_placements": (
        "SELECT s.number AS study_number, p.label, "
        "COALESCE(se.code, '') AS sensor_code, p.logger_code, "
        "p.zone, p.level, p.height_mm, p.note, p.created_at "
        "FROM mapping_placements p "
        "JOIN mapping_studies s ON s.id = p.study_id "
        "LEFT JOIN sensors se ON se.id = p.sensor_id "
        "ORDER BY s.number, p.label"
    ),
    "mapping_readings": (
        "SELECT s.number AS study_number, p.label AS placement_label, "
        "r.recorded_at, r.temp_milli, r.source "
        "FROM mapping_readings r "
        "JOIN mapping_studies s ON s.id = r.study_id "
        "JOIN mapping_placements p ON p.id = r.placement_id "
        "ORDER BY s.number, p.label, r.recorded_at"
    ),
    "sensor_calibration_plans": (
        "SELECT se.code AS sensor_code, p.interval_days, "
        "p.tolerance_milli, p.provider, p.active, p.note, "
        "p.created_at, p.updated_at "
        "FROM sensor_calibration_plans p "
        "JOIN sensors se ON se.id = p.sensor_id ORDER BY se.code"
    ),
    "sensor_calibrations": (
        "SELECT se.code AS sensor_code, k.certificate_ref, "
        "k.calibrated_at, k.due_at, k.interval_days, "
        "k.as_found_milli, k.as_left_milli, k.tolerance_milli, "
        "k.result, k.provider, k.note, k.created_at "
        "FROM sensor_calibrations k "
        "JOIN sensors se ON se.id = k.sensor_id "
        "ORDER BY se.code, k.calibrated_at, k.certificate_ref"
    ),
    "suppliers": (
        "SELECT code, name, email, payment_terms_days, status, "
        "note, created_at, closed_at FROM suppliers ORDER BY code"
    ),
    "purchase_orders": (
        "SELECT po.number, s.code AS supplier_code, po.status, "
        "po.expected_at, po.note, po.created_at, po.approved_at, "
        "po.cancelled_at, po.cancel_reason "
        "FROM purchase_orders po "
        "JOIN suppliers s ON s.id = po.supplier_id ORDER BY po.number"
    ),
    "purchase_order_lines": (
        "SELECT po.number AS purchase_order_number, ln.line_no, "
        "ln.item_code, ln.description, ln.qty_ordered, "
        "ln.unit_cents, ln.qty_received, ln.qty_rejected "
        "FROM purchase_order_lines ln "
        "JOIN purchase_orders po ON po.id = ln.purchase_order_id "
        "ORDER BY po.number, ln.line_no"
    ),
    "purchase_receipts": (
        "SELECT po.number AS purchase_order_number, "  # noqa: S608
        f"{_RECEIPT_POSITION}, "
        "r.received_at, r.reference, r.note, r.actor, r.created_at "
        "FROM purchase_receipts r "
        "JOIN purchase_orders po ON po.id = r.purchase_order_id "
        "ORDER BY po.number, r.id"
    ),
    "purchase_receipt_lines": (
        "SELECT po.number AS purchase_order_number, "
        "(SELECT COUNT(*) FROM purchase_receipts earlier "
        "WHERE earlier.purchase_order_id = r.purchase_order_id "
        "AND earlier.id < r.id) AS receipt_index, "
        "ln.line_no AS purchase_order_line_no, "
        "rl.qty_received, rl.qty_rejected "
        "FROM purchase_receipt_lines rl "
        "JOIN purchase_receipts r ON r.id = rl.receipt_id "
        "JOIN purchase_orders po ON po.id = r.purchase_order_id "
        "JOIN purchase_order_lines ln "
        "ON ln.id = rl.purchase_order_line_id "
        "ORDER BY po.number, r.id, ln.line_no"
    ),
    "supplier_invoices": (
        "SELECT s.code AS supplier_code, i.invoice_number, "
        "po.number AS purchase_order_number, i.issued_at, "
        "i.due_at, i.note, i.created_at, i.voided_at, i.void_reason "
        "FROM supplier_invoices i "
        "JOIN suppliers s ON s.id = i.supplier_id "
        "JOIN purchase_orders po ON po.id = i.purchase_order_id "
        "ORDER BY s.code, i.invoice_number"
    ),
    "supplier_invoice_lines": (
        "SELECT s.code AS supplier_code, i.invoice_number, "  # noqa: S608
        f"{_INVOICE_LINE_POSITION}, "
        "COALESCE(ln.line_no, 0) AS purchase_order_line_no, "
        "il.description, il.qty, il.unit_cents "
        "FROM supplier_invoice_lines il "
        "JOIN supplier_invoices i ON i.id = il.supplier_invoice_id "
        "JOIN suppliers s ON s.id = i.supplier_id "
        "LEFT JOIN purchase_order_lines ln "
        "ON ln.id = il.purchase_order_line_id "
        "ORDER BY s.code, i.invoice_number, il.id"
    ),
    "supplier_payments": (
        "SELECT s.code AS supplier_code, i.invoice_number, "
        "p.paid_at, p.amount_cents, p.reference, p.note, p.actor, "
        "p.created_at "
        "FROM supplier_payments p "
        "JOIN supplier_invoices i ON i.id = p.supplier_invoice_id "
        "JOIN suppliers s ON s.id = i.supplier_id "
        "ORDER BY s.code, i.invoice_number, p.paid_at, "
        "p.amount_cents, p.reference, p.note, p.actor, p.created_at, "
        "p.id"
    ),
    "crossdock_lanes": (
        "SELECT loc.code AS location_code, ln.dwell_sla_minutes, "
        "ln.status, ln.note, ln.created_at, ln.retired_at "
        "FROM crossdock_lanes ln "
        "JOIN locations loc ON loc.id = ln.location_id "
        "ORDER BY loc.code"
    ),
    "crossdock_flows": (
        "SELECT f.number, loc.code AS lane_code, "
        "r.reference AS receipt_reference, c.code AS customer_code, "
        "p.sku, rl.lot_code AS receipt_lot_code, "
        "COALESCE(o.reference, '') AS order_reference, "
        "COALESCE(lo.lot_code, '') AS lot_code, f.status, "
        "f.expected_qty, f.staged_qty, f.damaged_qty, "
        "f.allocated_qty, f.dispatched_qty, f.diverted_qty, "
        "f.exception_kind, f.exception_note, f.planned_at, "
        "f.staged_at, f.dispatched_at, f.closed_at, f.note, "
        "f.created_at "
        "FROM crossdock_flows f "
        "JOIN crossdock_lanes ln ON ln.id = f.lane_id "
        "JOIN locations loc ON loc.id = ln.location_id "
        "JOIN receipts r ON r.id = f.receipt_id "
        "JOIN customers c ON c.id = r.customer_id "
        "JOIN products p ON p.id = f.product_id "
        "JOIN receipt_lines rl ON rl.id = f.receipt_line_id "
        "LEFT JOIN orders o ON o.id = f.order_id "
        "LEFT JOIN lots lo ON lo.id = f.lot_id "
        "ORDER BY f.number"
    ),
    "crossdock_flow_allocations": (
        "SELECT f.number AS flow_number, "
        "o.reference AS order_reference, p.sku, "
        "lo.lot_code, loc.code AS location_code, "
        "a.qty_units AS allocation_qty_units, "
        "a.status AS allocation_status, "
        "a.created_at AS allocation_created_at, "
        "fa.qty_units, fa.created_at "
        "FROM crossdock_flow_allocations fa "
        "JOIN crossdock_flows f ON f.id = fa.flow_id "
        "JOIN orders o ON o.id = fa.order_id "
        "JOIN allocations a ON a.id = fa.allocation_id "
        "JOIN order_lines ol ON ol.id = a.order_line_id "
        "JOIN products p ON p.id = ol.product_id "
        "JOIN lots lo ON lo.id = a.lot_id "
        "JOIN locations loc ON loc.id = a.location_id "
        "ORDER BY f.number, fa.created_at, o.reference, p.sku, "
        "lo.lot_code, loc.code, a.qty_units, a.status, "
        "a.created_at, fa.qty_units, fa.id"
    ),
}

OPS5_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "mapping_studies": ("mapping_studies", "chambers"),
    "mapping_placements": ("mapping_placements", "mapping_studies", "sensors"),
    "mapping_readings": ("mapping_readings", "mapping_studies", "mapping_placements"),
    "sensor_calibration_plans": ("sensor_calibration_plans", "sensors"),
    "sensor_calibrations": ("sensor_calibrations", "sensors"),
    "suppliers": ("suppliers",),
    "purchase_orders": ("purchase_orders", "suppliers"),
    "purchase_order_lines": ("purchase_order_lines", "purchase_orders"),
    "purchase_receipts": ("purchase_receipts", "purchase_orders"),
    "purchase_receipt_lines": (
        "purchase_receipt_lines",
        "purchase_receipts",
        "purchase_orders",
        "purchase_order_lines",
    ),
    "supplier_invoices": ("supplier_invoices", "suppliers", "purchase_orders"),
    "supplier_invoice_lines": (
        "supplier_invoice_lines",
        "supplier_invoices",
        "suppliers",
        "purchase_order_lines",
    ),
    "supplier_payments": ("supplier_payments", "supplier_invoices", "suppliers"),
    "crossdock_lanes": ("crossdock_lanes", "locations"),
    "crossdock_flows": (
        "crossdock_flows",
        "crossdock_lanes",
        "locations",
        "receipts",
        "customers",
        "products",
        "receipt_lines",
        "orders",
        "lots",
    ),
    "crossdock_flow_allocations": (
        "crossdock_flow_allocations",
        "crossdock_flows",
        "orders",
        "allocations",
        "order_lines",
        "products",
        "lots",
        "locations",
    ),
}

# Version 11: incidents, onboarding, transport. Orders are not
# snapshot entities, so a transport stop names its order by
# reference and links only when that order already exists; an
# incident names its site and chamber by code, a case its
# customer and template by code.
OPS6_SNAPSHOT_QUERIES: dict[str, str] = {
    "incidents": (
        "SELECT i.number, i.category, i.severity, i.status, "
        "i.title, i.description, COALESCE(s.code, '') AS site_code, "
        "COALESCE(ch.code, '') AS chamber_code, i.reported_by, "
        "i.occurred_at, i.reported_at, i.containment, "
        "i.root_cause, i.excursion_ref, i.claim_ref, "
        "i.work_order_ref, i.effectiveness_result, "
        "i.effectiveness_note, i.effectiveness_checked_by, "
        "i.effectiveness_checked_at, i.closed_at, "
        "i.closure_note, i.cancel_reason, i.created_at, "
        "i.updated_at FROM incidents i "
        "LEFT JOIN sites s ON s.id = i.site_id "
        "LEFT JOIN chambers ch ON ch.id = i.chamber_id "
        "ORDER BY i.number"
    ),
    "incident_timeline": (
        "SELECT i.number AS incident_number, t.kind, t.body, "
        "t.author, t.entry_at, t.created_at "
        "FROM incident_timeline t "
        "JOIN incidents i ON i.id = t.incident_id "
        "ORDER BY i.number, t.entry_at, t.kind, t.body, "
        "t.author, t.created_at, t.id"
    ),
    "incident_actions": (
        "SELECT i.number AS incident_number, a.kind, "
        "a.description, a.owner, a.due_date, a.status, "
        "a.completed_at, a.completion_note, a.cancel_reason, "
        "a.created_at, a.updated_at "
        "FROM incident_actions a "
        "JOIN incidents i ON i.id = a.incident_id "
        "ORDER BY i.number, a.due_date, a.description, "
        "a.created_at, a.id"
    ),
    "onboarding_templates": (
        "SELECT code, name, status, review_interval_days, note, "
        "created_at, retired_at FROM onboarding_templates "
        "ORDER BY code"
    ),
    "onboarding_template_items": (
        "SELECT t.code AS template_code, i.item_code, i.label, "
        "i.kind, i.required, i.requires_expiry "
        "FROM onboarding_template_items i "
        "JOIN onboarding_templates t ON t.id = i.template_id "
        "ORDER BY t.code, i.item_code"
    ),
    "onboarding_cases": (
        "SELECT c.number, cu.code AS customer_code, "
        "t.code AS template_code, c.status, c.risk_rating, "
        "c.submitted_at, c.decided_at, c.decision_reason, "
        "c.approved_at, c.next_review_at, c.last_reviewed_at, "
        "c.suspended_at, c.suspension_reason, c.note, "
        "c.created_at, c.updated_at "
        "FROM onboarding_cases c "
        "JOIN customers cu ON cu.id = c.customer_id "
        "JOIN onboarding_templates t ON t.id = c.template_id "
        "ORDER BY c.number"
    ),
    "onboarding_documents": (
        "SELECT c.number AS case_number, d.item_code, d.label, "
        "d.kind, d.required, d.requires_expiry, d.status, "
        "d.reference, d.issued_at, d.expires_at, "
        "d.verified_at, d.verified_by, d.rejection_reason, "
        "d.waiver_reason, d.note, d.created_at, d.updated_at "
        "FROM onboarding_documents d "
        "JOIN onboarding_cases c ON c.id = d.case_id "
        "ORDER BY c.number, d.item_code"
    ),
    "transport_routes": (
        "SELECT number, route_date, vehicle_plate, driver_name, "
        "status, planned_depart_at, departed_at, completed_at, "
        "cancelled_at, cancel_reason, temp_min_milli, "
        "temp_max_milli, fuel_cents, tolls_cents, driver_cents, "
        "note, created_at FROM transport_routes ORDER BY number"
    ),
    "transport_stops": (
        "SELECT r.number AS route_number, s.sequence, "
        "o.reference AS order_reference, s.status, "
        "s.planned_at, s.arrived_at, s.departed_at, "
        "s.expected_qty, s.received_qty, s.signature_name, "
        "s.exception_kind, s.exception_note, s.note, "
        "s.created_at FROM transport_stops s "
        "JOIN transport_routes r ON r.id = s.route_id "
        "JOIN orders o ON o.id = s.order_id "
        "ORDER BY r.number, s.sequence"
    ),
    "transport_temp_checks": (
        "SELECT r.number AS route_number, k.checked_at, "
        "k.temp_milli, k.note, k.created_at "
        "FROM transport_temp_checks k "
        "JOIN transport_routes r ON r.id = k.route_id "
        "ORDER BY r.number, k.checked_at, k.temp_milli, "
        "k.note, k.created_at, k.id"
    ),
}

OPS6_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "incidents": ("incidents", "sites", "chambers"),
    "incident_timeline": ("incident_timeline", "incidents"),
    "incident_actions": ("incident_actions", "incidents"),
    "onboarding_templates": ("onboarding_templates",),
    "onboarding_template_items": (
        "onboarding_template_items",
        "onboarding_templates",
    ),
    "onboarding_cases": (
        "onboarding_cases",
        "customers",
        "onboarding_templates",
    ),
    "onboarding_documents": ("onboarding_documents", "onboarding_cases"),
    "transport_routes": ("transport_routes",),
    "transport_stops": ("transport_stops", "transport_routes", "orders"),
    "transport_temp_checks": ("transport_temp_checks", "transport_routes"),
}
