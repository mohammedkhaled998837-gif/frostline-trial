"""CSV exports for snapshot v42-v44 hold registers (ops37-ops39).

Three thin per-version modules consolidated into one spec table:
the pallet, container, and site hold registers. Columns reuse
the snapshot queries verbatim, and the exported ``OPS37``-
``OPS39`` names keep their original meaning and order for
:mod:`frostline.transfer_export`.
"""

from __future__ import annotations

from frostline.interchange_snapshot_ops16 import (
    OPS37_ENTITY_TABLES,
    OPS37_SNAPSHOT_QUERIES,
    OPS38_ENTITY_TABLES,
    OPS38_SNAPSHOT_QUERIES,
    OPS39_ENTITY_TABLES,
    OPS39_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_ops16_22 import _bind, _ExportSpec
from frostline.transfer_export_ops30_36 import _HOLD_COLUMNS

_OPS37 = _ExportSpec(
    columns={"pallet_holds": f"pallet_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS37_SNAPSHOT_QUERIES,
    entity_tables=OPS37_ENTITY_TABLES,
)

_OPS38 = _ExportSpec(
    columns={"container_holds": f"container_plate {_HOLD_COLUMNS}"},
    snapshot_queries=OPS38_SNAPSHOT_QUERIES,
    entity_tables=OPS38_ENTITY_TABLES,
)

_OPS39 = _ExportSpec(
    columns={"site_holds": f"site_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS39_SNAPSHOT_QUERIES,
    entity_tables=OPS39_ENTITY_TABLES,
)

OPS37_EXPORT_QUERIES, OPS37_EXPORT_REQUIRED_TABLES = _bind(_OPS37)
OPS38_EXPORT_QUERIES, OPS38_EXPORT_REQUIRED_TABLES = _bind(_OPS38)
OPS39_EXPORT_QUERIES, OPS39_EXPORT_REQUIRED_TABLES = _bind(_OPS39)
