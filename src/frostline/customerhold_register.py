"""Customer holds: the register definition.

Split out of :mod:`frostline.customerhold`, which keeps the public
operations and re-exports the names here, so callers may import
them from either module. This module owns the vocabulary
(categories and severities), the field order, the cleaners the
snapshot importer spells its judgements with, the fail-closed
presentation of a stored hold, and the register specification
the shared hold service acts on.
"""

from __future__ import annotations

from frostline import audit, holds_service
from frostline.catalog_customers import CUSTOMER_STATUSES
from frostline.customerhold_schema import customerhold_present, require_customerhold_schema
from frostline.holds_common import SEVERITIES as SEVERITIES  # noqa: PLC0414
from frostline.holds_common import hold_cleaners, hold_fields

CATEGORIES: tuple[str, ...] = (
    "compliance",
    "documentation",
    "dispute",
    "quality",
    "safety",
    "other",
)
FIELDS = hold_fields("customer_code", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="customer hold",
    incoherent_label="customer hold",
    categories=CATEGORIES,
    code_field="customer_code",
    code_label="customer code",
    fields=FIELDS,
)

_SPEC = holds_service.hold_register(
    table="customer_holds",
    code_field="customer_code",
    code_label="customer code",
    label="customer hold",
    key_noun="customer",
    register_noun="customer",
    hold_kind="service",
    refuse_tail="receiving, picking, and shipping must not proceed",
    status_label="customer hold status",
    register_table="customers",
    register_statuses=CUSTOMER_STATUSES,
    blocked_status="closed",
    judge_all_rows=True,
    require_schema=require_customerhold_schema,
    schema_present=customerhold_present,
    cleaners=_CLEANERS,
    audit=audit.entity_recorder("customer_hold", "customer_hold"),
)
