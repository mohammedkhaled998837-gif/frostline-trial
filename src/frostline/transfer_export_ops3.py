"""CSV exports for operations domains, reusing snapshot queries."""

from __future__ import annotations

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
from frostline.interchange_snapshot_ops9 import (
    OPS9_ENTITY_TABLES,
    OPS9_SNAPSHOT_QUERIES,
    OPS10_ENTITY_TABLES,
    OPS10_SNAPSHOT_QUERIES,
    OPS11_ENTITY_TABLES,
    OPS11_SNAPSHOT_QUERIES,
    OPS12_ENTITY_TABLES,
    OPS12_SNAPSHOT_QUERIES,
    OPS13_ENTITY_TABLES,
    OPS13_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_workforce import _cols


def _export_queries(
    columns: dict[str, str], queries: dict[str, str]
) -> dict[str, tuple[tuple[str, ...], str]]:
    """Pair each entity's CSV columns with its snapshot query."""
    return {entity: (_cols(cols), queries[entity]) for entity, cols in columns.items()}


_COLUMNS: dict[str, str] = {
    "count_policies": (
        "code name status window_days a_min_velocity_units "
        "b_min_velocity_units a_frequency_days b_frequency_days "
        "c_frequency_days tolerance_bps count_minutes note "
        "created_by created_at updated_at activated_at retired_at"
    ),
    "count_schedule_items": (
        "policy_code location_code abc_class velocity_units "
        "last_counted_at due_date status labour_task_number "
        "count_started_at count_completed_at counted_by "
        "created_at updated_at completed_at"
    ),
    "portal_packs": (
        "number customer_code period_start period_end content_sha256 "
        "file_count total_bytes opening_balance_cents "
        "closing_balance_cents net_owed_cents directory "
        "generated_by created_at updated_at"
    ),
    "edi_interchanges": (
        "sender_id receiver_id control_number interchange_at "
        "source_name status transaction_count segment_count "
        "error_count received_at applied_at"
    ),
    "edi_staged_orders": (
        "sender_id control_number staged_order_index "
        "transaction_control order_reference customer_code "
        "requested_ship_at carrier note status error_count "
        "created_order_reference staged_at applied_at"
    ),
    "edi_staged_lines": (
        "sender_id control_number staged_order_index order_reference line_number sku qty_units uom"
    ),
    "edi_segment_errors": (
        "sender_id control_number staged_order_index segment_index "
        "segment_tag segment_text message created_at"
    ),
    "edi_acknowledgements": (
        "order_reference sender_id interchange_control_number "
        "receiver_id control_number segment_count generated_at"
    ),
}

OPS3_EXPORT_QUERIES = _export_queries(_COLUMNS, OPS3_SNAPSHOT_QUERIES)

OPS3_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS3_ENTITY_TABLES)

_OPS4_COLUMNS: dict[str, str] = {
    "yard_spots": "code name site_code kind status note created_at retired_at",
    "yard_vehicles": (
        "plate kind carrier_code reefer_setpoint_milli tolerance_milli "
        "status note created_at retired_at"
    ),
    "yard_stays": (
        "plate spot_code appointment_number status checked_in_at checked_out_at note created_at"
    ),
    "yard_moves": (
        "plate stay_checked_in_at stay_spot_code stay_checked_out_at "
        "from_spot_code to_spot_code kind moved_at actor note"
    ),
    "yard_temp_checks": (
        "plate stay_checked_in_at stay_spot_code stay_checked_out_at "
        "spot_code checked_at temp_milli setpoint_milli tolerance_milli "
        "deviation_milli excursion actor note"
    ),
    "currencies": "code name minor_units is_base status note created_at retired_at",
    "fx_rates": (
        "from_currency_code to_currency_code rate_numerator "
        "rate_denominator valid_from valid_to source status "
        "created_at retired_at"
    ),
    "rate_card_currencies": (
        "customer_code rate_card_name effective_from effective_to currency_code assigned_at"
    ),
    "invoice_currencies": (
        "invoice_number currency_code base_currency_code "
        "fx_rate_numerator fx_rate_denominator subtotal_base_cents "
        "tax_base_cents total_base_cents snapshotted_at"
    ),
    "contract_shortfall_billing": (
        "contract_number month invoice_number shortfall_unit_days "
        "storage_rate_cents fee_bps charge_cents billed_at billed_by "
        "released_at released_by release_reason"
    ),
}

OPS4_EXPORT_QUERIES = _export_queries(_OPS4_COLUMNS, OPS4_SNAPSHOT_QUERIES)

OPS4_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS4_ENTITY_TABLES)

_OPS5_COLUMNS: dict[str, str] = {
    "mapping_studies": (
        "number chamber_code protocol status window_start window_end "
        "tolerance_milli min_readings verdict started_at completed_at "
        "cancelled_at note created_at"
    ),
    "mapping_placements": (
        "study_number label sensor_code logger_code zone level height_mm note created_at"
    ),
    "mapping_readings": "study_number placement_label recorded_at temp_milli source",
    "sensor_calibration_plans": (
        "sensor_code interval_days tolerance_milli provider active note created_at updated_at"
    ),
    "sensor_calibrations": (
        "sensor_code certificate_ref calibrated_at due_at "
        "interval_days as_found_milli as_left_milli tolerance_milli "
        "result provider note created_at"
    ),
    "suppliers": ("code name email payment_terms_days status note created_at closed_at"),
    "purchase_orders": (
        "number supplier_code status expected_at note created_at "
        "approved_at cancelled_at cancel_reason"
    ),
    "purchase_order_lines": (
        "purchase_order_number line_no item_code description "
        "qty_ordered unit_cents qty_received qty_rejected"
    ),
    "purchase_receipts": (
        "purchase_order_number receipt_index received_at reference note actor created_at"
    ),
    "purchase_receipt_lines": (
        "purchase_order_number receipt_index purchase_order_line_no qty_received qty_rejected"
    ),
    "supplier_invoices": (
        "supplier_code invoice_number purchase_order_number "
        "issued_at due_at note created_at voided_at void_reason"
    ),
    "supplier_invoice_lines": (
        "supplier_code invoice_number line_index purchase_order_line_no description qty unit_cents"
    ),
    "supplier_payments": (
        "supplier_code invoice_number paid_at amount_cents reference note actor created_at"
    ),
    "crossdock_lanes": ("location_code dwell_sla_minutes status note created_at retired_at"),
    "crossdock_flows": (
        "number lane_code receipt_reference customer_code sku "
        "receipt_lot_code order_reference lot_code status "
        "expected_qty staged_qty damaged_qty allocated_qty "
        "dispatched_qty diverted_qty exception_kind exception_note "
        "planned_at staged_at dispatched_at closed_at note created_at"
    ),
    "crossdock_flow_allocations": (
        "flow_number order_reference sku lot_code location_code "
        "allocation_qty_units allocation_status "
        "allocation_created_at qty_units created_at"
    ),
}

OPS5_EXPORT_QUERIES = _export_queries(_OPS5_COLUMNS, OPS5_SNAPSHOT_QUERIES)

OPS5_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS5_ENTITY_TABLES)


_OPS6_COLUMNS: dict[str, str] = {
    "incidents": (
        "number category severity status title description "
        "site_code chamber_code reported_by occurred_at "
        "reported_at containment root_cause excursion_ref "
        "claim_ref work_order_ref effectiveness_result "
        "effectiveness_note effectiveness_checked_by "
        "effectiveness_checked_at closed_at closure_note "
        "cancel_reason created_at updated_at"
    ),
    "incident_timeline": "incident_number kind body author entry_at created_at",
    "incident_actions": (
        "incident_number kind description owner due_date status "
        "completed_at completion_note cancel_reason "
        "created_at updated_at"
    ),
    "onboarding_templates": ("code name status review_interval_days note created_at retired_at"),
    "onboarding_template_items": ("template_code item_code label kind required requires_expiry"),
    "onboarding_cases": (
        "number customer_code template_code status risk_rating "
        "submitted_at decided_at decision_reason approved_at "
        "next_review_at last_reviewed_at suspended_at "
        "suspension_reason note created_at updated_at"
    ),
    "onboarding_documents": (
        "case_number item_code label kind required "
        "requires_expiry status reference issued_at expires_at "
        "verified_at verified_by rejection_reason "
        "waiver_reason note created_at updated_at"
    ),
    "transport_routes": (
        "number route_date vehicle_plate driver_name status "
        "planned_depart_at departed_at completed_at "
        "cancelled_at cancel_reason temp_min_milli "
        "temp_max_milli fuel_cents tolls_cents driver_cents "
        "note created_at"
    ),
    "transport_stops": (
        "route_number sequence order_reference status "
        "planned_at arrived_at departed_at expected_qty "
        "received_qty signature_name exception_kind "
        "exception_note note created_at"
    ),
    "transport_temp_checks": "route_number checked_at temp_milli note created_at",
}

OPS6_EXPORT_QUERIES = _export_queries(_OPS6_COLUMNS, OPS6_SNAPSHOT_QUERIES)

OPS6_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS6_ENTITY_TABLES)


_OPS7_COLUMNS: dict[str, str] = {
    "scheduling_patterns": "code name cycle_days status note created_at retired_at",
    "scheduling_pattern_days": (
        "pattern_code day_index kind start_minute duration_minutes break_minutes role"
    ),
    "scheduling_assignments": (
        "worker_code pattern_code starts_on ends_on status note created_at ended_at ended_reason"
    ),
    "scheduling_leave_requests": (
        "number worker_code kind starts_on ends_on minutes status "
        "reason decided_by decided_at decision_reason created_at"
    ),
    "scheduling_roster_entries": (
        "worker_code assignment_pattern_code assignment_starts_on "
        "work_date starts_at ends_at break_minutes role status "
        "leave_number note created_at cancelled_at cancelled_reason"
    ),
    "scheduling_swap_requests": (
        "number entry_worker_code entry_work_date entry_starts_at "
        "entry_ends_at other_worker_code other_work_date "
        "other_starts_at other_ends_at status reason decided_by "
        "decided_at decision_reason created_at"
    ),
    "scheduling_leave_policies": (
        "worker_code kind minutes_per_month cap_minutes "
        "enforce_balance status created_at updated_at"
    ),
    "scheduling_leave_ledger": (
        "worker_code kind entry_kind minutes period leave_number note actor created_at"
    ),
    "scheduling_coverage_requirements": (
        "role weekday start_minute required_headcount status created_at updated_at"
    ),
    "fixed_assets": (
        "code name category status site_code equipment_code "
        "acquired_on cost_cents salvage_cents useful_life_months "
        "method declining_rate_bp disposed_on disposal_kind "
        "proceeds_cents gain_loss_cents disposal_note note "
        "created_at updated_at"
    ),
    "asset_revaluations": (
        "asset_code revalued_on previous_book_cents "
        "new_book_cents delta_cents remaining_life_months "
        "reason created_at"
    ),
    "service_sla_policies": "priority response_minutes resolution_minutes updated_at",
    "service_tickets": (
        "number customer_code category priority status subject "
        "description channel requester_name requester_email "
        "assignee opened_at first_response_at response_due_at "
        "resolution_due_at resolved_at resolution_note closed_at "
        "reopened_count csat_score csat_comment csat_at "
        "created_at updated_at"
    ),
    "service_ticket_messages": ("ticket_number kind author_role author body entry_at created_at"),
}

OPS7_EXPORT_QUERIES = _export_queries(_OPS7_COLUMNS, OPS7_SNAPSHOT_QUERIES)

OPS7_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS7_ENTITY_TABLES)


_OPS8_COLUMNS: dict[str, str] = {
    "cost_centres": "code name kind status site_code manager note created_at updated_at",
    "budgets": (
        "year status approved_at approved_by locked_at locked_by note created_at updated_at"
    ),
    "budget_lines": (
        "budget_year cost_centre_code category month amount_cents created_at updated_at"
    ),
    "budget_actuals": (
        "budget_year cost_centre_code category month amount_cents source reference note created_at"
    ),
    "budget_revisions": (
        "budget_year revision_no kind cost_centre_code category "
        "month old_amount_cents new_amount_cents reason actor "
        "created_at"
    ),
    "training_courses": (
        "code title category validity_months duration_minutes "
        "assessment_required status description created_at updated_at"
    ),
    "training_course_roles": "course_code role",
    "training_sessions": (
        "number course_code scheduled_on trainer location capacity "
        "status completed_on cancelled_reason created_at updated_at"
    ),
    "training_enrolments": (
        "session_number worker_code status assessment score_percent enrolled_at marked_at"
    ),
    "training_competencies": (
        "worker_code course_code achieved_on expires_on source "
        "session_number certificate_ref note recorded_at"
    ),
    "visitor_companies": (
        "code name kind status insurance_expiry insurance_reference "
        "contact_name contact_email contact_phone approved_at "
        "created_at updated_at"
    ),
    "visits": (
        "number visitor_name company_code site_code host purpose "
        "status expected_from expected_until checked_in_at "
        "checked_out_at badge_number induction_ack_at "
        "escort_required vehicle_plate cancel_reason created_at "
        "updated_at"
    ),
}

OPS8_EXPORT_QUERIES = _export_queries(_OPS8_COLUMNS, OPS8_SNAPSHOT_QUERIES)

OPS8_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS8_ENTITY_TABLES)


_OPS9_COLUMNS: dict[str, str] = {
    "permits": (
        "number permit_type site_code chamber_code location_detail "
        "work_description issuer acceptor status valid_from "
        "valid_until issued_at accepted_at suspended_at "
        "suspension_reason closed_at closed_by handback_note "
        "cancel_reason created_at updated_at"
    ),
    "permit_hazards": "permit_number description risk_level created_at",
    "permit_controls": ("permit_number description confirmed_at confirmed_by created_at"),
    "permit_isolations": (
        "permit_number point method lock_reference isolated_at "
        "isolated_by restored_at restored_by created_at"
    ),
    "permit_events": "permit_number kind at actor_name note",
    "document_retention_policies": (
        "category retention_years disposition_action description created_at updated_at"
    ),
    "documents": (
        "number title category owner site_code status "
        "current_version review_interval_months effective_date "
        "review_due_date approved_at approved_by obsolete_date "
        "obsolete_reason legal_hold legal_hold_reason "
        "legal_hold_at disposed_date disposition_method "
        "disposed_by created_at updated_at"
    ),
    "document_versions": (
        "document_number version_no change_summary author created_at superseded_at"
    ),
    "document_acknowledgements": (
        "document_number version_no worker_code required_at acknowledged_at"
    ),
    "risks": (
        "number category status title description cause "
        "consequence site_code chamber_code owner identified_by "
        "identified_on inherent_likelihood inherent_impact "
        "inherent_score residual_likelihood residual_impact "
        "residual_score review_interval_days last_reviewed_on "
        "next_review_date accepted_by accepted_at "
        "acceptance_note closed_at closure_note created_at "
        "updated_at"
    ),
    "risk_controls": (
        "risk_number description kind effectiveness status owner created_at updated_at"
    ),
    "risk_actions": (
        "risk_number description owner due_date "
        "target_likelihood target_impact status completed_at "
        "completion_note cancel_reason created_at updated_at"
    ),
    "risk_reviews": (
        "risk_number kind likelihood impact score reviewer note "
        "reviewed_on next_review_date created_at"
    ),
}

OPS9_EXPORT_QUERIES = _export_queries(_OPS9_COLUMNS, OPS9_SNAPSHOT_QUERIES)

OPS9_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS9_ENTITY_TABLES)

_OPS10_COLUMNS: dict[str, str] = {
    "portal_tokens": (
        "customer_code label token_prefix scopes status daily_limit "
        "expires_at last_used_at created_at created_by revoked_at "
        "revoked_by revoke_reason"
    ),
    "portal_access_log": (
        "customer_code token_customer_code token_prefix "
        "token_created_at scope resource outcome reason accessed_at"
    ),
    "portal_token_usage": (
        "token_customer_code token_prefix token_created_at usage_date request_count"
    ),
    "credit_note_currencies": (
        "credit_note_number currency_code base_currency_code "
        "fx_rate_numerator fx_rate_denominator amount_base_cents "
        "snapshotted_at"
    ),
}

OPS10_EXPORT_QUERIES = _export_queries(_OPS10_COLUMNS, OPS10_SNAPSHOT_QUERIES)

OPS10_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS10_ENTITY_TABLES)

_OPS11_COLUMNS: dict[str, str] = {
    "webhook_subscriptions": (
        "name url secret_prefix event_prefixes status created_at created_by updated_at updated_by"
    ),
    "webhook_deliveries": (
        "subscription_name event_type entity entity_id payload "
        "status attempt_count next_attempt_at last_attempt_at "
        "last_status_code last_error created_at delivered_at"
    ),
    "webhook_delivery_attempts": (
        "subscription_name delivery_event_type delivery_payload "
        "attempt_no outcome status_code error attempted_at"
    ),
}

OPS11_EXPORT_QUERIES = _export_queries(_OPS11_COLUMNS, OPS11_SNAPSHOT_QUERIES)

OPS11_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS11_ENTITY_TABLES)

_OPS12_COLUMNS: dict[str, str] = {
    "report_subscriptions": (
        "name report_kind cadence weekday day_of_month send_time "
        "format recipients status next_due_at last_run_at "
        "created_at created_by updated_at updated_by"
    ),
    "report_subscription_runs": (
        "subscription_name period_start period_end format recipients note ran_at ran_by"
    ),
}

OPS12_EXPORT_QUERIES = _export_queries(_OPS12_COLUMNS, OPS12_SNAPSHOT_QUERIES)

OPS12_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS12_ENTITY_TABLES)

_OPS13_COLUMNS: dict[str, str] = {
    "api_keys": (
        "name key_prefix scopes status expires_at last_used_at "
        "usage_count created_at created_by revoked_at revoked_by revoke_reason"
    ),
    "retention_policies": (
        "target retain_days status note created_at created_by updated_at updated_by"
    ),
    "retention_sweeps": "target cutoff_at retain_days rows_deleted batches note swept_at swept_by",
}

OPS13_EXPORT_QUERIES = _export_queries(_OPS13_COLUMNS, OPS13_SNAPSHOT_QUERIES)

OPS13_EXPORT_REQUIRED_TABLES: dict[str, tuple[str, ...]] = dict(OPS13_ENTITY_TABLES)
