"""Snapshot version 7 export queries: contracts, detention, tax.

Split out of :mod:`frostline.interchange_snapshot` the same way the
version 6 queries split. Every row is keyed by operator codes, never
internal ids: contracts by number (a renewal names its source
contract by number), tiers under their contract, detention
assignments and billing links by appointment number, tax
jurisdictions by code, rules by jurisdiction, kind, and window
start, profiles by customer, and invoice tax lines by invoice
number and charge kind. Invoices are not snapshot entities, so a
detention billing link and an invoice tax line link on import only
when their invoice already exists, exactly as tempering billing
links do.
"""

from __future__ import annotations

COMMERCIAL_SNAPSHOT_QUERIES: dict[str, str] = {
    # Ordered by window start so a renewal lands after the contract
    # it renews, whose window ends before the renewal begins.
    "customer_contracts": (
        "SELECT ct.number, c.code AS customer_code, ct.status, "
        "ct.valid_from, ct.valid_to, ct.committed_units_per_month, "
        "ct.shortfall_fee_bps, ct.sla_reference, ct.note, "
        "COALESCE(src.number, '') AS renewed_from_number, "
        "ct.created_by, ct.created_at, ct.updated_at, "
        "ct.activated_at, ct.terminated_at, ct.termination_reason "
        "FROM customer_contracts ct "
        "JOIN customers c ON c.id = ct.customer_id "
        "LEFT JOIN customer_contracts src ON src.id = ct.renewed_from_id "
        "ORDER BY ct.valid_from, ct.number"
    ),
    "contract_tiers": (
        "SELECT ct.number AS contract_number, t.min_unit_days, "
        "t.storage_cents_per_unit_day, t.receiving_cents_per_unit, "
        "t.picking_cents_per_unit, t.shipping_cents_per_order "
        "FROM contract_tiers t "
        "JOIN customer_contracts ct ON ct.id = t.contract_id "
        "ORDER BY ct.number, t.min_unit_days"
    ),
    "dock_detention_assignments": (
        "SELECT a.number AS appointment_number, c.code AS customer_code, "
        "assign.assigned_at, assign.assigned_by, assign.note "
        "FROM dock_detention_assignments assign "
        "JOIN dock_appointments a ON a.id = assign.appointment_id "
        "JOIN customers c ON c.id = assign.customer_id "
        "ORDER BY a.number"
    ),
    # Ordered by billed_at so a released stale link lands before the
    # active link that replaced it, as with tempering billing.
    "dock_detention_billing": (
        "SELECT a.number AS appointment_number, "
        "i.number AS invoice_number, b.detention_minutes, "
        "b.charge_cents, b.billed_at, b.billed_by, b.released_at, "
        "b.released_by, b.release_reason "
        "FROM dock_detention_billing b "
        "JOIN dock_appointments a ON a.id = b.appointment_id "
        "JOIN invoices i ON i.id = b.invoice_id "
        "ORDER BY a.number, b.billed_at, i.number"
    ),
    "tax_jurisdictions": (
        "SELECT code, name, status, note, created_at, retired_at "
        "FROM tax_jurisdictions ORDER BY code"
    ),
    "tax_rules": (
        "SELECT j.code AS jurisdiction_code, r.charge_kind, "
        "r.rate_bps, r.valid_from, r.valid_to, r.status, r.note, "
        "r.created_at, r.retired_at "
        "FROM tax_rules r "
        "JOIN tax_jurisdictions j ON j.id = r.jurisdiction_id "
        "ORDER BY j.code, r.charge_kind, r.valid_from, r.id"
    ),
    "customer_tax_profiles": (
        "SELECT c.code AS customer_code, j.code AS jurisdiction_code, "
        "p.exempt, p.exemption_certificate, p.exemption_expires_on, "
        "p.note, p.updated_at "
        "FROM customer_tax_profiles p "
        "JOIN customers c ON c.id = p.customer_id "
        "JOIN tax_jurisdictions j ON j.id = p.jurisdiction_id "
        "ORDER BY c.code"
    ),
    "invoice_tax_lines": (
        "SELECT i.number AS invoice_number, t.jurisdiction_code, "
        "t.charge_kind, t.taxable_cents, t.rate_bps, t.tax_cents, "
        "t.source, t.reason "
        "FROM invoice_tax_lines t "
        "JOIN invoices i ON i.id = t.invoice_id "
        "ORDER BY i.number, t.charge_kind, t.rate_bps, t.source, t.id"
    ),
}

# Tables each version 7 section needs, its own first, including the
# joined tables its export query reads and import resolves through.
COMMERCIAL_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "customer_contracts": ("customer_contracts", "customers"),
    "contract_tiers": ("contract_tiers", "customer_contracts"),
    "dock_detention_assignments": (
        "dock_detention_assignments",
        "dock_appointments",
        "customers",
    ),
    "dock_detention_billing": (
        "dock_detention_billing",
        "dock_appointments",
        "invoices",
    ),
    "tax_jurisdictions": ("tax_jurisdictions",),
    "tax_rules": ("tax_rules", "tax_jurisdictions"),
    "customer_tax_profiles": (
        "customer_tax_profiles",
        "customers",
        "tax_jurisdictions",
    ),
    "invoice_tax_lines": ("invoice_tax_lines", "invoices"),
}
