"""Data interchange: JSON snapshots, order feeds, labels, shipment files.

CSV transfer (``transfer``) moves one entity at a time for operators.
This module is the system-to-system surface, re-exporting its parts:

- A **JSON snapshot** (``interchange_snapshot`` export,
  ``interchange_import`` import) carries the catalog, inventory,
  sites and transfers, quality, and maintenance state in one
  versioned document keyed by operator codes, never internal ids,
  so it can seed a new site or reconcile two systems. Import
  resolves natural keys under an explicit conflict policy and is
  all-or-nothing when anything is invalid.
- **Order import** (``interchange_orders``) accepts bulk orders as
  CSV or JSON with per-order atomicity.
- **Labels** (``interchange_labels``) render printable lot and
  location labels with Code 39 barcodes.
- **Feeds** (``interchange_feed``) export the audit trail as JSON
  Lines, stock changes since a timestamp, and the fixed-width
  shipment file (Frostline layout) with a strict parser. That layout
  is not EDIFACT, X12, or any other standard EDI format; EDI 940/945
  lives in the separate ``edi`` commands.
"""

from __future__ import annotations

from frostline.interchange_feed import (
    EDI_RECORD_LENGTH,
    SHIPMENT_RECORD_LENGTH,
    audit_feed,
    audit_feed_jsonl,
    export_shipments_edi,
    export_shipments_fixed_width,
    parse_shipments_edi,
    parse_shipments_fixed_width,
    stock_changes,
)
from frostline.interchange_import import import_snapshot, import_snapshot_file
from frostline.interchange_labels import (
    code39_checksum,
    code39_encode,
    label_sheet,
    location_label,
    lot_label,
    sanitize_label_code,
)
from frostline.interchange_orders import import_orders, import_orders_file
from frostline.interchange_snapshot import (
    CONFLICT_POLICIES,
    SNAPSHOT_ENTITIES,
    SNAPSHOT_FORMAT,
    SNAPSHOT_SCHEMA_VERSION,
    export_snapshot,
    export_snapshot_file,
)

__all__ = [
    "CONFLICT_POLICIES",
    "EDI_RECORD_LENGTH",
    "SHIPMENT_RECORD_LENGTH",
    "SNAPSHOT_ENTITIES",
    "SNAPSHOT_FORMAT",
    "SNAPSHOT_SCHEMA_VERSION",
    "audit_feed",
    "audit_feed_jsonl",
    "code39_checksum",
    "code39_encode",
    "export_shipments_edi",
    "export_shipments_fixed_width",
    "export_snapshot",
    "export_snapshot_file",
    "import_orders",
    "import_orders_file",
    "import_snapshot",
    "import_snapshot_file",
    "label_sheet",
    "location_label",
    "lot_label",
    "parse_shipments_edi",
    "parse_shipments_fixed_width",
    "sanitize_label_code",
    "stock_changes",
]
