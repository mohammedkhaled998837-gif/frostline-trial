"""CSV export definitions for claims, waves, and recalls.

Split out of :mod:`frostline.transfer_export` the same way the
snapshot handlers split by domain. The queries are the snapshot
version 6 queries themselves, so CSV and snapshot can never disagree
about a row's shape: column order is fixed here, rows are code-keyed
and sorted by the shared query, and money stays exact integer
cents. A claim line names its damage event operationally and a wave
member its order by reference, matching the snapshot format.
"""

from __future__ import annotations

from frostline.interchange_snapshot_ops import (
    OPS_ENTITY_TABLES,
    OPS_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_workforce import _cols

_COLUMNS: dict[str, str] = {
    "insurance_policies": (
        "code insurer coverage_kind deductible_cents limit_cents valid_from "
        "valid_to status note created_at cancelled_at"
    ),
    "insurance_claims": (
        "number policy_code cause status incident_start_at incident_end_at "
        "description deductible_cents approved_cents payout_cents "
        "payout_date payout_reference decision_note created_by submitted_at "
        "decided_at paid_at closed_at created_at updated_at"
    ),
    "insurance_claim_lines": (
        "claim_number event_customer_code event_sku event_lot_code "
        "event_location_code event_qty_units event_reason event_disposition "
        "event_status event_reported_by event_reported_at customer_code sku "
        "lot_code qty_units unit_value_cents note"
    ),
    "insurance_claim_evidence": (
        "claim_number kind reference excursion_sensor_code excursion_started_at note created_at"
    ),
    "picking_waves": (
        "number status zone chamber_code note labour_task_number created_at "
        "released_at completed_at cancelled_at cancel_reason"
    ),
    "wave_orders": (
        "wave_number order_reference status failure_reason added_at "
        "reserved_at removed_at remove_reason"
    ),
    "recalls": (
        "number customer_code sku status severity reason scope_lot_codes "
        "scope_expiry_from scope_expiry_to scope_received_from "
        "scope_received_to write_off_reason note opened_at contained_at "
        "closed_at cancelled_at created_at updated_at"
    ),
    "recall_lots": (
        "recall_number customer_code sku lot_code lot_status_at_open "
        "on_hand_units_at_open shipped_units_at_open containment "
        "containment_note contained_at"
    ),
    "recall_exposures": (
        "recall_number customer_code order_reference lot_customer_code "
        "lot_sku lot_code shipped_units returned_units destroyed_units "
        "written_off_units notified_at note"
    ),
    "recall_recoveries": (
        "recall_number customer_code order_reference lot_customer_code "
        "lot_sku lot_code kind qty_units reference reason recorded_by "
        "recorded_at"
    ),
}

OPS_EXPORT_QUERIES: dict[str, tuple[tuple[str, ...], str]] = {
    entity: (_cols(columns), OPS_SNAPSHOT_QUERIES[entity]) for entity, columns in _COLUMNS.items()
}

OPS_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS_ENTITY_TABLES)
