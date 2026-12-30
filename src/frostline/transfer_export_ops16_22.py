"""CSV exports for snapshot v21-v27 entities (ops16-ops22).

Seven thin per-version modules consolidated into one spec table:
address book contacts, saved views, units and holidays, FX
reference rates, site opening hours, holiday packs, and dock door
blackouts. Columns reuse the snapshot queries verbatim, and the
exported ``OPS16``-``OPS22`` names keep their original meaning and
order for :mod:`frostline.transfer_export`.
"""

from __future__ import annotations

from dataclasses import dataclass

from frostline.interchange_snapshot_ops16 import (
    OPS16_ENTITY_TABLES,
    OPS16_SNAPSHOT_QUERIES,
    OPS17_ENTITY_TABLES,
    OPS17_SNAPSHOT_QUERIES,
    OPS18_ENTITY_TABLES,
    OPS18_SNAPSHOT_QUERIES,
    OPS19_ENTITY_TABLES,
    OPS19_SNAPSHOT_QUERIES,
    OPS20_ENTITY_TABLES,
    OPS20_SNAPSHOT_QUERIES,
    OPS21_ENTITY_TABLES,
    OPS21_SNAPSHOT_QUERIES,
    OPS22_ENTITY_TABLES,
    OPS22_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_ops3 import _export_queries


@dataclass(frozen=True)
class _ExportSpec:
    """One version's CSV columns beside its snapshot definitions."""

    columns: dict[str, str]
    snapshot_queries: dict[str, str]
    entity_tables: dict[str, tuple[str, ...]]


def _bind(
    spec: _ExportSpec,
) -> tuple[dict[str, tuple[tuple[str, ...], str]], dict[str, tuple[str, ...]]]:
    """Pair a spec's export queries with its required tables."""
    return (
        _export_queries(spec.columns, spec.snapshot_queries),
        dict(spec.entity_tables),
    )


_OPS16 = _ExportSpec(
    columns={
        "contacts": (
            "name kind organisation notes status created_at created_by updated_at updated_by"
        ),
        "contact_methods": "contact_name contact_kind method_type value position",
        "contact_tags": "contact_name contact_kind tag",
    },
    snapshot_queries=OPS16_SNAPSHOT_QUERIES,
    entity_tables=OPS16_ENTITY_TABLES,
)

_OPS17 = _ExportSpec(
    columns={
        "saved_views": (
            "name entity filter_json owner shared is_default "
            "created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS17_SNAPSHOT_QUERIES,
    entity_tables=OPS17_ENTITY_TABLES,
)

_OPS18 = _ExportSpec(
    columns={
        "units_of_measure": (
            "code name dimension factor_num factor_den status description "
            "created_at created_by updated_at updated_by retired_at "
            "retired_reason"
        ),
        "holidays": (
            "holiday_date name site_code recurring note created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS18_SNAPSHOT_QUERIES,
    entity_tables=OPS18_ENTITY_TABLES,
)

_OPS19 = _ExportSpec(
    columns={
        "fx_reference_rates": (
            "base_currency quote_currency rate_date rate_text source note "
            "created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS19_SNAPSHOT_QUERIES,
    entity_tables=OPS19_ENTITY_TABLES,
)

_OPS20 = _ExportSpec(
    columns={
        "site_hours_profiles": (
            "site_code timezone note created_at created_by updated_at updated_by"
        ),
        "site_opening_hours": (
            "site_code weekday opens_at closes_at created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS20_SNAPSHOT_QUERIES,
    entity_tables=OPS20_ENTITY_TABLES,
)

_OPS21 = _ExportSpec(
    columns={
        "holiday_packs": (
            "code name description source created_at created_by updated_at updated_by"
        ),
        "holiday_pack_entries": (
            "pack_code holiday_date name recurring note created_at created_by updated_at updated_by"
        ),
    },
    snapshot_queries=OPS21_SNAPSHOT_QUERIES,
    entity_tables=OPS21_ENTITY_TABLES,
)

_OPS22 = _ExportSpec(
    columns={
        "dock_door_blackouts": (
            "door_code starts_at ends_at reason status created_at created_by "
            "updated_at updated_by cancelled_at cancelled_by"
        ),
    },
    snapshot_queries=OPS22_SNAPSHOT_QUERIES,
    entity_tables=OPS22_ENTITY_TABLES,
)

OPS16_EXPORT_QUERIES, OPS16_EXPORT_REQUIRED_TABLES = _bind(_OPS16)
OPS17_EXPORT_QUERIES, OPS17_EXPORT_REQUIRED_TABLES = _bind(_OPS17)
OPS18_EXPORT_QUERIES, OPS18_EXPORT_REQUIRED_TABLES = _bind(_OPS18)
OPS19_EXPORT_QUERIES, OPS19_EXPORT_REQUIRED_TABLES = _bind(_OPS19)
OPS20_EXPORT_QUERIES, OPS20_EXPORT_REQUIRED_TABLES = _bind(_OPS20)
OPS21_EXPORT_QUERIES, OPS21_EXPORT_REQUIRED_TABLES = _bind(_OPS21)
OPS22_EXPORT_QUERIES, OPS22_EXPORT_REQUIRED_TABLES = _bind(_OPS22)
