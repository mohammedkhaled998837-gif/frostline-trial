"""Snapshot version 8 export queries.

Count policies, portal packs, and EDI. Split out of
:mod:`frostline.interchange_snapshot` the same way the version 6
and 7 queries split; the version 9 queries live in
:mod:`frostline.interchange_snapshot_yard_currency` and are
re-exported below. Rows are keyed by operator codes, never
internal ids: count policies by code, schedule items by policy,
location, and due date (the labour task they raised by number, the
count that satisfied them by location and start, since counts are
not snapshot entities), statement packs by number, EDI
interchanges by sender and control number, and acknowledgements by
their outbound control number.

A staged order's reference can repeat inside one interchange (the
duplicate is itself staged as an error), so staged orders also
carry their position within the interchange; lines and segment
errors name that position. The position is export order, not an
internal id, and a restore recreates the same sequence.
"""

from __future__ import annotations

# Position of each staged order inside its interchange, shared by
# the staged-order, line, and segment-error queries so the three
# sections always agree about which order is which.
_STAGED_POSITION = (
    "(SELECT COUNT(*) FROM edi_staged_orders earlier "
    "WHERE earlier.interchange_id = s.interchange_id "
    "AND earlier.id < s.id) AS staged_order_index"
)

OPS3_SNAPSHOT_QUERIES: dict[str, str] = {
    "count_policies": (
        "SELECT code, name, status, window_days, a_min_velocity_units, "
        "b_min_velocity_units, a_frequency_days, b_frequency_days, "
        "c_frequency_days, tolerance_bps, count_minutes, note, "
        "created_by, created_at, updated_at, activated_at, retired_at "
        "FROM count_policies ORDER BY code"
    ),
    "count_schedule_items": (
        "SELECT p.code AS policy_code, l.code AS location_code, "
        "i.abc_class, i.velocity_units, i.last_counted_at, i.due_date, "
        "i.status, COALESCE(t.number, '') AS labour_task_number, "
        "COALESCE(c.started_at, '') AS count_started_at, "
        "COALESCE(c.completed_at, '') AS count_completed_at, "
        "COALESCE(c.counted_by, '') AS counted_by, "
        "i.created_at, i.updated_at, i.completed_at "
        "FROM count_schedule_items i "
        "JOIN count_policies p ON p.id = i.policy_id "
        "JOIN locations l ON l.id = i.location_id "
        "LEFT JOIN labour_tasks t ON t.id = i.labour_task_id "
        "LEFT JOIN counts c ON c.id = i.count_id "
        "ORDER BY p.code, l.code, i.due_date, i.id"
    ),
    "portal_packs": (
        "SELECT pk.number, c.code AS customer_code, pk.period_start, "
        "pk.period_end, pk.content_sha256, pk.file_count, "
        "pk.total_bytes, pk.opening_balance_cents, "
        "pk.closing_balance_cents, pk.net_owed_cents, pk.directory, "
        "pk.generated_by, pk.created_at, pk.updated_at "
        "FROM portal_packs pk "
        "JOIN customers c ON c.id = pk.customer_id ORDER BY pk.number"
    ),
    "edi_interchanges": (
        "SELECT sender_id, receiver_id, control_number, "
        "interchange_at, source_name, status, transaction_count, "
        "segment_count, error_count, received_at, applied_at "
        "FROM edi_interchanges ORDER BY sender_id, control_number"
    ),
    "edi_staged_orders": (
        "SELECT i.sender_id, i.control_number, "  # noqa: S608
        f"{_STAGED_POSITION}, "
        "s.transaction_control, s.order_reference, s.customer_code, "
        "s.requested_ship_at, s.carrier, s.note, s.status, "
        "s.error_count, s.created_order_reference, s.staged_at, "
        "s.applied_at "
        "FROM edi_staged_orders s "
        "JOIN edi_interchanges i ON i.id = s.interchange_id "
        "ORDER BY i.sender_id, i.control_number, s.id"
    ),
    "edi_staged_lines": (
        "SELECT i.sender_id, i.control_number, "  # noqa: S608
        f"{_STAGED_POSITION}, "
        "s.order_reference, l.line_number, l.sku, l.qty_units, l.uom "
        "FROM edi_staged_lines l "
        "JOIN edi_staged_orders s ON s.id = l.staged_order_id "
        "JOIN edi_interchanges i ON i.id = s.interchange_id "
        "ORDER BY i.sender_id, i.control_number, s.id, "
        "l.line_number, l.id"
    ),
    "edi_segment_errors": (
        "SELECT i.sender_id, i.control_number, "
        "CASE WHEN s.id IS NULL THEN -1 ELSE "
        "(SELECT COUNT(*) FROM edi_staged_orders earlier "
        "WHERE earlier.interchange_id = s.interchange_id "
        "AND earlier.id < s.id) END AS staged_order_index, "
        "e.segment_index, e.segment_tag, e.segment_text, e.message, "
        "e.created_at "
        "FROM edi_segment_errors e "
        "JOIN edi_interchanges i ON i.id = e.interchange_id "
        "LEFT JOIN edi_staged_orders s ON s.id = e.staged_order_id "
        "ORDER BY i.sender_id, i.control_number, e.id"
    ),
    "edi_acknowledgements": (
        "SELECT a.order_reference, "
        "COALESCE(i.sender_id, '') AS sender_id, "
        "COALESCE(i.control_number, '') AS interchange_control_number, "
        "a.receiver_id, a.control_number, a.segment_count, "
        "a.generated_at "
        "FROM edi_acknowledgements a "
        "LEFT JOIN edi_interchanges i ON i.id = a.interchange_id "
        "ORDER BY a.control_number"
    ),
}

# Tables each version 8 section needs, its own first, including the
# joined tables its export query reads and import resolves through.
OPS3_ENTITY_TABLES: dict[str, tuple[str, ...]] = {
    "count_policies": ("count_policies",),
    "count_schedule_items": (
        "count_schedule_items",
        "count_policies",
        "locations",
        "labour_tasks",
        "counts",
    ),
    "portal_packs": ("portal_packs", "customers"),
    "edi_interchanges": ("edi_interchanges",),
    "edi_staged_orders": ("edi_staged_orders", "edi_interchanges"),
    "edi_staged_lines": (
        "edi_staged_lines",
        "edi_staged_orders",
        "edi_interchanges",
    ),
    "edi_segment_errors": (
        "edi_segment_errors",
        "edi_interchanges",
        "edi_staged_orders",
    ),
    "edi_acknowledgements": ("edi_acknowledgements", "edi_interchanges"),
}

# Version 9 queries live in ``interchange_snapshot_yard_currency``
# (split for size); re-exported here so existing imports keep working.
from frostline.interchange_snapshot_yard_currency import _STAY_JOINS as _STAY_JOINS  # noqa: E402, PLC0414
from frostline.interchange_snapshot_yard_currency import _STAY_KEY as _STAY_KEY  # noqa: E402, PLC0414
from frostline.interchange_snapshot_yard_currency import (  # noqa: E402
    OPS4_ENTITY_TABLES as OPS4_ENTITY_TABLES,  # noqa: PLC0414
)
from frostline.interchange_snapshot_yard_currency import (  # noqa: E402
    OPS4_SNAPSHOT_QUERIES as OPS4_SNAPSHOT_QUERIES,  # noqa: PLC0414
)
