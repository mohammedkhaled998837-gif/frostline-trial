"""Snapshot import core: the entity handler registry and importer.

Every snapshot entity has one ``import_<entity>`` handler in a
sibling ``interchange_import_*`` module. This module collects those
handlers in dependency order, refuses a missing or duplicate
handler at import time, and holds :class:`_Importer`, which applies
one snapshot under a conflict policy while collecting per-row
errors. The public entry points stay in
:mod:`frostline.interchange_import`, which re-exports this core.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import (
    interchange_import_api_keys,
    interchange_import_assethold,
    interchange_import_assets,
    interchange_import_blackout,
    interchange_import_budgets,
    interchange_import_calibremind,
    interchange_import_chamberbudget,
    interchange_import_chamberhold,
    interchange_import_claims,
    interchange_import_claims_lines,
    interchange_import_contacts,
    interchange_import_containerhold,
    interchange_import_contracts,
    interchange_import_counts_policy,
    interchange_import_credithold,
    interchange_import_crossdock,
    interchange_import_currency,
    interchange_import_customerhold,
    interchange_import_defrost,
    interchange_import_detention,
    interchange_import_dock,
    interchange_import_documents,
    interchange_import_doorhold,
    interchange_import_doormaint,
    interchange_import_edi,
    interchange_import_edi_coherence,
    interchange_import_energy,
    interchange_import_flags,
    interchange_import_fx,
    interchange_import_holidaypack,
    interchange_import_incidents,
    interchange_import_labour,
    interchange_import_locationhold,
    interchange_import_maintenance,
    interchange_import_mapping,
    interchange_import_master,
    interchange_import_onboarding,
    interchange_import_operators,
    interchange_import_pallethold,
    interchange_import_pallets,
    interchange_import_payables,
    interchange_import_permits,
    interchange_import_portal,
    interchange_import_portal_tokens,
    interchange_import_purchasing,
    interchange_import_quality,
    interchange_import_quality_ncr,
    interchange_import_quarantine,
    interchange_import_recall,
    interchange_import_recall_recovery,
    interchange_import_report_subscriptions,
    interchange_import_returns,
    interchange_import_risks,
    interchange_import_scheduling,
    interchange_import_scheduling_balances,
    interchange_import_sensorhold,
    interchange_import_servicedesk,
    interchange_import_sitehold,
    interchange_import_sitehours,
    interchange_import_sites,
    interchange_import_sla,
    interchange_import_stock,
    interchange_import_supplierhold,
    interchange_import_tax,
    interchange_import_tempering,
    interchange_import_templates,
    interchange_import_training,
    interchange_import_transport,
    interchange_import_units,
    interchange_import_vehiclehold,
    interchange_import_views,
    interchange_import_visitors,
    interchange_import_waves,
    interchange_import_webhooks,
    interchange_import_webhooks_coherence,
    interchange_import_yard,
    interchange_import_yard_stays,
)
from frostline import interchange_import_common as _common
from frostline.errors import DatabaseError, FrostlineError, NotFoundError
from frostline.interchange_snapshot import SNAPSHOT_ENTITIES
from frostline.inventory_common import record_movement

__all__ = ["_HANDLERS", "_HANDLER_MODULES", "_Importer", "_handler_for"]

_HANDLER_MODULES = (  # import_<entity> in the siblings, dependency order
    interchange_import_api_keys,
    interchange_import_assethold,
    interchange_import_assets,
    interchange_import_blackout,
    interchange_import_budgets,
    interchange_import_calibremind,
    interchange_import_chamberbudget,
    interchange_import_chamberhold,
    interchange_import_claims,
    interchange_import_claims_lines,
    interchange_import_contacts,
    interchange_import_containerhold,
    interchange_import_contracts,
    interchange_import_counts_policy,
    interchange_import_credithold,
    interchange_import_crossdock,
    interchange_import_currency,
    interchange_import_customerhold,
    interchange_import_defrost,
    interchange_import_detention,
    interchange_import_dock,
    interchange_import_edi,
    interchange_import_edi_coherence,
    interchange_import_energy,
    interchange_import_flags,
    interchange_import_fx,
    interchange_import_holidaypack,
    interchange_import_incidents,
    interchange_import_labour,
    interchange_import_locationhold,
    interchange_import_maintenance,
    interchange_import_documents,
    interchange_import_doorhold,
    interchange_import_doormaint,
    interchange_import_onboarding,
    interchange_import_operators,
    interchange_import_mapping,
    interchange_import_master,
    interchange_import_pallethold,
    interchange_import_pallets,
    interchange_import_payables,
    interchange_import_permits,
    interchange_import_portal,
    interchange_import_portal_tokens,
    interchange_import_purchasing,
    interchange_import_quality,
    interchange_import_quality_ncr,
    interchange_import_quarantine,
    interchange_import_recall,
    interchange_import_recall_recovery,
    interchange_import_report_subscriptions,
    interchange_import_returns,
    interchange_import_risks,
    interchange_import_scheduling,
    interchange_import_scheduling_balances,
    interchange_import_sensorhold,
    interchange_import_servicedesk,
    interchange_import_sitehours,
    interchange_import_sites,
    interchange_import_sla,
    interchange_import_stock,
    interchange_import_supplierhold,
    interchange_import_tax,
    interchange_import_tempering,
    interchange_import_templates,
    interchange_import_training,
    interchange_import_transport,
    interchange_import_units,
    interchange_import_vehiclehold,
    interchange_import_views,
    interchange_import_visitors,
    interchange_import_waves,
    interchange_import_webhooks,
    interchange_import_yard,
    interchange_import_yard_stays,
    interchange_import_sitehold,
)


def _handler_for(key: str, modules: tuple[Any, ...]) -> Any:
    """The one ``import_<key>`` handler among ``modules``.

    A snapshot entity with no handler, or two modules claiming the
    same entity, is a wiring bug in this package, not bad input:
    name it with a typed error at import time instead of letting
    ``next`` raise ``StopIteration`` or silently pick the first.
    """
    found = [getattr(m, f"import_{key}") for m in modules if hasattr(m, f"import_{key}")]
    if not found:
        raise DatabaseError(f"no snapshot import handler for entity {key!r}")
    if len(found) > 1:
        raise DatabaseError(f"duplicate snapshot import handler for entity {key!r}")
    return found[0]


_HANDLERS: dict[str, Any] = {key: _handler_for(key, _HANDLER_MODULES) for key in SNAPSHOT_ENTITIES}


class _Importer:
    """Applies one snapshot under a conflict policy, collecting errors."""

    def __init__(self, conn: sqlite3.Connection, *, on_conflict: str, actor: str | None) -> None:
        self.conn = conn
        self.on_conflict = on_conflict
        self.actor = actor
        self.counts = {e: {"created": 0, "updated": 0, "skipped": 0} for e in SNAPSHOT_ENTITIES}
        self.errors: list[dict[str, str]] = []
        self.created_keys: set[tuple[str, str]] = set()  # for terminal-parent guards

    def was_created(self, entity: str, key: str) -> bool:
        return (entity, key) in self.created_keys

    def upsert(
        self,
        entity: str,
        key: str,
        existing_id: int | None,
        *,
        insert_sql: str,
        insert_params: tuple[Any, ...],
        update_sql: str,
        update_params: tuple[Any, ...],
        before_update: Any = None,
    ) -> None:
        """Insert a new key or apply the policy; guards judge real writes."""
        if existing_id is None:
            self.conn.execute(insert_sql, insert_params)
            self.counts[entity]["created"] += 1
            self.created_keys.add((entity, key))
        elif self.conflict(entity, key) == "update":
            if before_update is not None:
                before_update()
            self.conn.execute(update_sql, update_params)
            self.counts[entity]["updated"] += 1

    def conflict(self, entity: str, key: str) -> str:
        """Decide an existing key under the policy; ``fail`` records, then skips."""
        if self.on_conflict in ("fail", "skip"):
            if self.on_conflict == "fail":
                self.errors.append({"entity": entity, "key": key, "error": "already exists"})
            self.counts[entity]["skipped"] += 1
            return "skip"
        return "update"

    def run(self, snapshot: dict[str, Any]) -> None:
        validators: dict[str, Any] = {  # run after their section
            "insurance_claim_lines": lambda: interchange_import_claims_lines.validate_claim_money(
                self, snapshot["insurance_claims"], snapshot["insurance_claim_lines"]
            ),
            "wave_orders": lambda: interchange_import_waves.validate_wave_coherence(
                self, snapshot["picking_waves"], snapshot["wave_orders"]
            ),
            "edi_segment_errors": lambda: interchange_import_edi_coherence.validate_edi_coherence(
                self,
                snapshot["edi_interchanges"],
                snapshot["edi_staged_orders"],
                snapshot["edi_segment_errors"],
            ),
            "yard_temp_checks": lambda: interchange_import_yard_stays.validate_yard_coherence(
                self, snapshot["yard_stays"], snapshot["yard_moves"]
            ),
            "mapping_readings": lambda: interchange_import_mapping.validate_mapping_coherence(
                self, snapshot["mapping_studies"]
            ),
            "supplier_payments": lambda: interchange_import_payables.validate_purchasing_coherence(
                self, snapshot["purchase_orders"], snapshot["supplier_invoices"]
            ),
            "crossdock_flow_allocations": lambda: (
                interchange_import_crossdock.validate_crossdock_coherence(
                    self, snapshot["crossdock_lanes"], snapshot["crossdock_flows"]
                )
            ),
            "incident_actions": lambda: interchange_import_incidents.validate_incident_coherence(
                self, snapshot["incidents"]
            ),
            "onboarding_documents": lambda: (
                interchange_import_onboarding.validate_onboarding_coherence(
                    self, snapshot["onboarding_cases"]
                )
            ),
            "transport_temp_checks": lambda: (
                interchange_import_transport.validate_transport_coherence(
                    self, snapshot["transport_routes"]
                )
            ),
            "scheduling_coverage_requirements": lambda: (
                interchange_import_scheduling_balances.validate_scheduling_coherence(
                    self, snapshot["scheduling_patterns"]
                )
            ),
            "asset_revaluations": lambda: interchange_import_assets.validate_asset_coherence(
                self, snapshot["fixed_assets"], snapshot["asset_revaluations"]
            ),
            "service_ticket_messages": lambda: (
                interchange_import_servicedesk.validate_servicedesk_coherence(
                    self, snapshot["service_tickets"]
                )
            ),
            "budget_revisions": lambda: interchange_import_budgets.validate_budget_coherence(
                self, snapshot["budgets"]
            ),
            "training_competencies": lambda: (
                interchange_import_training.validate_training_coherence(
                    self, snapshot["training_sessions"]
                )
            ),
            "visits": lambda: interchange_import_visitors.validate_visitor_coherence(
                self, snapshot["visits"]
            ),
            "permit_events": lambda: interchange_import_permits.validate_permit_coherence(
                self, snapshot["permits"]
            ),
            "document_acknowledgements": lambda: (
                interchange_import_documents.validate_document_coherence(
                    self, snapshot["documents"]
                )
            ),
            "risk_reviews": lambda: interchange_import_risks.validate_risk_coherence(
                self, snapshot["risks"]
            ),
            "webhook_delivery_attempts": lambda: (
                interchange_import_webhooks_coherence.validate_webhook_coherence(
                    self, snapshot["webhook_subscriptions"]
                )
            ),
            "report_subscription_runs": lambda: (
                interchange_import_report_subscriptions.validate_report_subscription_coherence(self)
            ),
            "message_template_versions": lambda: (
                interchange_import_templates.validate_template_coherence(
                    self, snapshot["message_templates"]
                )
            ),
            "scheduled_job_runs": lambda: interchange_import_templates.validate_job_coherence(
                self, snapshot["scheduled_jobs"]
            ),
            "contact_tags": lambda: interchange_import_contacts.validate_contact_coherence(
                self, snapshot["contacts"], snapshot["contact_methods"], snapshot["contact_tags"]
            ),
        }
        for entity in SNAPSHOT_ENTITIES:
            _HANDLERS[entity](self, snapshot[entity])
            if (validate := validators.get(entity)) is not None:
                validate()

    def _each(self, entity: str, rows: list[Any], handler: Any) -> None:
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                self.errors.append(
                    {"entity": entity, "key": f"#{index}", "error": "row must be an object"}
                )
                continue
            self.conn.execute("SAVEPOINT frostline_snapshot_row")
            counts = {name: dict(tally) for name, tally in self.counts.items()}
            created = set(self.created_keys)
            try:
                handler(row)
            except (FrostlineError, sqlite3.Error) as exc:
                # Per-row reporting is the contract for expected
                # failures: typed refusals and database rejections
                # (constraints, corrupt stored rows) name the row.
                self.conn.execute("ROLLBACK TO frostline_snapshot_row")
                self.counts, self.created_keys = counts, created
                self.errors.append({"entity": entity, "key": f"#{index}", "error": str(exc)})
            except BaseException:
                # Anything else is a handler bug, not a bad row:
                # roll the row back and let it propagate.
                self.conn.execute("ROLLBACK TO frostline_snapshot_row")
                self.counts, self.created_keys = counts, created
                raise
            finally:
                self.conn.execute("RELEASE frostline_snapshot_row")

    def _product_id(self, customer_code: str, sku: str) -> int:
        product_id = _common._lookup(
            self.conn,
            "SELECT p.id FROM products p JOIN customers c ON c.id = p.customer_id "
            "WHERE c.code = ? AND p.sku = ?",
            (customer_code, sku),
        )
        if product_id is None:
            raise NotFoundError("product", f"{customer_code}/{sku}")
        return product_id

    def _movement(self, *, kind: str, lot_id: int, location_id: int, qty: int) -> None:
        if qty == 0:
            return
        record_movement(
            self.conn,
            kind=kind,
            lot_id=lot_id,
            qty_units=qty,
            from_location_id=location_id if qty < 0 else None,
            to_location_id=location_id if qty > 0 else None,
            reference="SNAPSHOT-IMPORT",
            actor=self.actor,
            note="snapshot import",
        )
