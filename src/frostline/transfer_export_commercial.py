"""CSV export definitions for contracts, detention, and tax.

Split out of :mod:`frostline.transfer_export` the same way the
snapshot handlers split by domain. The queries are the snapshot
version 7 queries themselves, so CSV and snapshot can never
disagree about a row's shape: column order is fixed here, rows
are code-keyed and sorted by the shared query, and money stays
exact integer cents.
"""

from __future__ import annotations

from frostline.interchange_snapshot_commercial import (
    COMMERCIAL_ENTITY_TABLES,
    COMMERCIAL_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_workforce import _cols

_COLUMNS: dict[str, str] = {
    "customer_contracts": (
        "number customer_code status valid_from valid_to "
        "committed_units_per_month shortfall_fee_bps sla_reference "
        "note renewed_from_number created_by created_at updated_at "
        "activated_at terminated_at termination_reason"
    ),
    "contract_tiers": (
        "contract_number min_unit_days storage_cents_per_unit_day "
        "receiving_cents_per_unit picking_cents_per_unit "
        "shipping_cents_per_order"
    ),
    "dock_detention_assignments": ("appointment_number customer_code assigned_at assigned_by note"),
    "dock_detention_billing": (
        "appointment_number invoice_number detention_minutes "
        "charge_cents billed_at billed_by released_at released_by "
        "release_reason"
    ),
    "tax_jurisdictions": "code name status note created_at retired_at",
    "tax_rules": (
        "jurisdiction_code charge_kind rate_bps valid_from valid_to "
        "status note created_at retired_at"
    ),
    "customer_tax_profiles": (
        "customer_code jurisdiction_code exempt exemption_certificate "
        "exemption_expires_on note updated_at"
    ),
    "invoice_tax_lines": (
        "invoice_number jurisdiction_code charge_kind taxable_cents "
        "rate_bps tax_cents source reason"
    ),
}

COMMERCIAL_EXPORT_QUERIES: dict[str, tuple[tuple[str, ...], str]] = {
    entity: (_cols(columns), COMMERCIAL_SNAPSHOT_QUERIES[entity])
    for entity, columns in _COLUMNS.items()
}

COMMERCIAL_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(COMMERCIAL_ENTITY_TABLES)
