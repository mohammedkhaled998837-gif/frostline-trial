"""Lot recalls: scope, containment, customer exposure, recovery.

A recall is raised against one product with an optional scope (lot
codes, an expiry range, a received window; every given criterion must
match, and no criterion means every lot of the product). Opening a
recall snapshots the affected lots with their on-hand and shipped
quantities, plus one exposure row per customer/order/lot that
received shipped units, taken from shipped allocations. The snapshot
is evidence: stock that arrives or ships afterwards does not rewrite
what the recall covered, and a lot created later that would have
matched the scope needs its own recall or a scope decision by the
operator, never a silent inclusion.

Containment quarantines every affected lot through the guarded lot
status transition, which is what blocks FEFO allocation (only
``available`` lots allocate). A lot with reserved units cannot leave
``available`` until the reservations are released or shipped, so
containment reports those lots as blocked and the recall stays
``open`` until a re-run contains everything; re-running is
idempotent.

Recovery accounts for shipped units per exposure (``returned``
against an RMA, ``destroyed``, ``written_off``); closure requires
every shipped unit accounted for or explicitly written off. Lots
stay quarantined after closure; releasing them is a separate
quality decision, never a side effect of closing the paperwork.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ValidationError
from frostline.inventory_common import product_label, product_row
from frostline.recall_common import _exposure_rows as _exposure_rows  # noqa: PLC0414
from frostline.recall_common import _lot_rows as _lot_rows  # noqa: PLC0414
from frostline.recall_common import _recall_dict as _recall_dict  # noqa: PLC0414
from frostline.recall_common import _recall_row as _recall_row  # noqa: PLC0414
from frostline.recall_common import _require_status as _require_status  # noqa: PLC0414
from frostline.recall_common import exposure_dict as exposure_dict  # noqa: PLC0414
from frostline.recall_common import require_str as require_str  # noqa: PLC0414
from frostline.recall_schema import require_recall_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_text,
)

RECALL_STATUSES = ("open", "contained", "closed", "cancelled")
RECALL_SEVERITIES = ("low", "medium", "high", "critical")
RECOVERY_KINDS = ("returned", "destroyed", "written_off")
TERMINAL_STATUSES = ("closed", "cancelled")

audit_recall = audit.entity_recorder("recall", "recall")


def open_recall(
    conn: sqlite3.Connection,
    *,
    customer_code: str,
    sku: str,
    reason: str,
    severity: str = "high",
    lot_codes: Sequence[str] | None = None,
    expiry_from: str = "",
    expiry_to: str = "",
    received_from: str = "",
    received_to: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Open a recall and snapshot affected lots and customer exposures."""
    require_recall_schema(conn)
    product = product_row(
        conn, require_str(customer_code, field="customer code"), require_str(sku, field="sku")
    )
    clean_reason = require_text(require_str(reason, field="reason"), field="reason")
    clean_severity = require_choice(
        require_str(severity, field="severity"), RECALL_SEVERITIES, field="severity"
    )
    clean_note = optional_text(require_str(note, field="note"), field="note")
    scope = _clean_scope(lot_codes, expiry_from, expiry_to, received_from, received_to)
    with db_module.transaction(conn):
        lots = _affected_lots(conn, int(product["id"]), scope)
        if not lots:
            raise ValidationError(
                f"recall scope matches no lots of {product_label(conn, int(product['id']))}; "
                "check the lot codes and date ranges before opening a recall"
            )
        number = _next_number(conn)
        stamp = now_ts()
        cursor = conn.execute(
            "INSERT INTO recalls (number, product_id, status, severity, reason, "
            "scope_lot_codes, scope_expiry_from, scope_expiry_to, "
            "scope_received_from, scope_received_to, note, opened_at, "
            "created_at, updated_at) VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?)",
            (
                number,
                product["id"],
                clean_severity,
                clean_reason,
                ",".join(scope["lot_codes"]),
                scope["expiry_from"],
                scope["expiry_to"],
                scope["received_from"],
                scope["received_to"],
                clean_note,
                stamp,
                stamp,
                stamp,
            ),
        )
        recall_id = int(cursor.lastrowid or 0)
        for lot in lots:
            conn.execute(
                "INSERT INTO recall_lots (recall_id, lot_id, lot_code, "
                "lot_status_at_open, on_hand_units_at_open, "
                "shipped_units_at_open) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    recall_id,
                    lot["id"],
                    lot["lot_code"],
                    lot["status"],
                    int(lot["on_hand_units"]),
                    int(lot["shipped_units"]),
                ),
            )
        lot_ids = [int(lot["id"]) for lot in lots]
        marks = ", ".join("?" for _ in lot_ids)
        exposures = conn.execute(
            "SELECT o.customer_id AS customer_id, o.reference AS order_reference, "  # noqa: S608
            "a.lot_id AS lot_id, SUM(a.qty_units) AS shipped_units "
            "FROM allocations a JOIN order_lines ol ON ol.id = a.order_line_id "
            "JOIN orders o ON o.id = ol.order_id "
            f"WHERE a.status = 'shipped' AND a.lot_id IN ({marks}) "
            "GROUP BY o.customer_id, o.reference, a.lot_id "
            "ORDER BY o.reference, a.lot_id",
            lot_ids,
        ).fetchall()
        for exposure in exposures:
            conn.execute(
                "INSERT INTO recall_exposures (recall_id, customer_id, "
                "order_reference, lot_id, shipped_units) VALUES (?, ?, ?, ?, ?)",
                (
                    recall_id,
                    exposure["customer_id"],
                    exposure["order_reference"],
                    exposure["lot_id"],
                    int(exposure["shipped_units"]),
                ),
            )
        audit_recall(
            conn,
            actor,
            "open",
            number,
            {
                "product": product_label(conn, int(product["id"])),
                "severity": clean_severity,
                "reason": clean_reason,
                "affected_lots": [str(lot["lot_code"]) for lot in lots],
                "on_hand_units": sum(int(lot["on_hand_units"]) for lot in lots),
                "shipped_units": sum(int(item["shipped_units"]) for item in exposures),
            },
        )
        return _recall_dict(conn, _recall_row(conn, number))


def get_recall(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_recall_schema(conn)
    return _recall_dict(conn, _recall_row(conn, number))


# Listing, containment, and notification live in ``recall_actions``
# (split for size); re-exported here so callers see one recall module.
from frostline.recall_actions import contain_recall as contain_recall  # noqa: E402, PLC0414
from frostline.recall_actions import list_recalls as list_recalls  # noqa: E402, PLC0414
from frostline.recall_actions import mark_notified as mark_notified  # noqa: E402, PLC0414

# Scope cleaning and affected-lot selection live in ``recall_scope``
# (split for size); re-exported here so callers see one recall module.
from frostline.recall_scope import (  # noqa: E402
    _affected_lots,
    _clean_scope,
    _next_number,
)
