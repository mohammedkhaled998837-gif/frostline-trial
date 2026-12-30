"""CSV exports for snapshot v35-v41 hold registers (ops30-ops36).

Seven thin per-version modules consolidated into one spec table:
the chamber access, dock door, sensor, customer, location, asset,
and vehicle hold registers. Columns reuse the snapshot queries
verbatim, and the exported ``OPS30``-``OPS36`` names keep their
original meaning and order for :mod:`frostline.transfer_export`.
"""

from __future__ import annotations

from frostline.interchange_snapshot_ops16 import (
    OPS30_ENTITY_TABLES,
    OPS30_SNAPSHOT_QUERIES,
    OPS31_ENTITY_TABLES,
    OPS31_SNAPSHOT_QUERIES,
    OPS32_ENTITY_TABLES,
    OPS32_SNAPSHOT_QUERIES,
    OPS33_ENTITY_TABLES,
    OPS33_SNAPSHOT_QUERIES,
    OPS34_ENTITY_TABLES,
    OPS34_SNAPSHOT_QUERIES,
    OPS35_ENTITY_TABLES,
    OPS35_SNAPSHOT_QUERIES,
    OPS36_ENTITY_TABLES,
    OPS36_SNAPSHOT_QUERIES,
)
from frostline.transfer_export_ops16_22 import _bind, _ExportSpec

_HOLD_COLUMNS = (
    "category severity reason note review_by status created_at "
    "created_by updated_at updated_by released_at released_by "
    "release_note"
)

_OPS30 = _ExportSpec(
    columns={"chamber_access_holds": f"chamber_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS30_SNAPSHOT_QUERIES,
    entity_tables=OPS30_ENTITY_TABLES,
)

_OPS31 = _ExportSpec(
    columns={"dock_door_holds": f"door_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS31_SNAPSHOT_QUERIES,
    entity_tables=OPS31_ENTITY_TABLES,
)

_OPS32 = _ExportSpec(
    columns={"sensor_holds": f"sensor_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS32_SNAPSHOT_QUERIES,
    entity_tables=OPS32_ENTITY_TABLES,
)

_OPS33 = _ExportSpec(
    columns={"customer_holds": f"customer_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS33_SNAPSHOT_QUERIES,
    entity_tables=OPS33_ENTITY_TABLES,
)

_OPS34 = _ExportSpec(
    columns={"location_holds": f"location_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS34_SNAPSHOT_QUERIES,
    entity_tables=OPS34_ENTITY_TABLES,
)

_OPS35 = _ExportSpec(
    columns={"asset_holds": f"asset_code {_HOLD_COLUMNS}"},
    snapshot_queries=OPS35_SNAPSHOT_QUERIES,
    entity_tables=OPS35_ENTITY_TABLES,
)

_OPS36 = _ExportSpec(
    columns={"vehicle_holds": f"vehicle_plate {_HOLD_COLUMNS}"},
    snapshot_queries=OPS36_SNAPSHOT_QUERIES,
    entity_tables=OPS36_ENTITY_TABLES,
)

OPS30_EXPORT_QUERIES, OPS30_EXPORT_REQUIRED_TABLES = _bind(_OPS30)
OPS31_EXPORT_QUERIES, OPS31_EXPORT_REQUIRED_TABLES = _bind(_OPS31)
OPS32_EXPORT_QUERIES, OPS32_EXPORT_REQUIRED_TABLES = _bind(_OPS32)
OPS33_EXPORT_QUERIES, OPS33_EXPORT_REQUIRED_TABLES = _bind(_OPS33)
OPS34_EXPORT_QUERIES, OPS34_EXPORT_REQUIRED_TABLES = _bind(_OPS34)
OPS35_EXPORT_QUERIES, OPS35_EXPORT_REQUIRED_TABLES = _bind(_OPS35)
OPS36_EXPORT_QUERIES, OPS36_EXPORT_REQUIRED_TABLES = _bind(_OPS36)
