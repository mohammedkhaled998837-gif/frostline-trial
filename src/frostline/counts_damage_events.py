"""Damage event records: vocabulary, queries, and resolution.

Split from :mod:`frostline.counts_damage` at the event-record seam;
reporting damage (which moves stock) and quarantine handling stay
there and in ``counts_damage_quarantine``. ``counts_damage``
re-exports these names so callers keep one module to import.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, db
from frostline.counts_reports import _coerce_date
from frostline.errors import NotFoundError, StateError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_positive_int,
    require_text,
    where_clause,
)

DISPOSITIONS = ("quarantine", "dispose", "return")

_audit_damage = audit.entity_recorder("damage_event", "damage")
DAMAGE_STATUSES = ("open", "resolved")

_EVENT_SELECT = """
SELECT damage_events.*, lots.lot_code AS lot_code,
       products.sku AS sku, products.name AS product_name,
       customers.code AS customer_code, locations.code AS location_code
FROM damage_events
JOIN lots ON lots.id = damage_events.lot_id
JOIN products ON products.id = lots.product_id
JOIN customers ON customers.id = products.customer_id
JOIN locations ON locations.id = damage_events.location_id
"""


def _event_dict(row: sqlite3.Row) -> dict[str, Any]:
    entry = row_to_dict(row)
    entry["lot"] = f"{row['customer_code']}:{row['sku']}:{row['lot_code']}"
    return entry


def get_damage_event(conn: sqlite3.Connection, event_id: int) -> dict[str, Any]:
    row = conn.execute(f"{_EVENT_SELECT} WHERE damage_events.id = ?", (event_id,)).fetchone()
    if row is None:
        raise NotFoundError("damage event", event_id)
    return _event_dict(row)


def list_damage_events(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    customer_code: str | None = None,
    disposition: str | None = None,
    since: str | date | None = None,
    until: str | date | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_positive_int(limit, field="limit")
    clauses: list[str] = []
    params: list[object] = []
    if status is not None:
        clauses.append("damage_events.status = ?")
        params.append(require_choice(status, DAMAGE_STATUSES, field="status"))
    if disposition is not None:
        clauses.append("damage_events.disposition = ?")
        params.append(require_choice(disposition, DISPOSITIONS, field="disposition"))
    if customer_code is not None:
        clauses.append("customers.code = ?")
        params.append(require_text(customer_code, field="customer code").upper())
    if since is not None:
        clauses.append("substr(damage_events.reported_at, 1, 10) >= ?")
        params.append(format_date(_coerce_date(since)))
    if until is not None:
        clauses.append("substr(damage_events.reported_at, 1, 10) <= ?")
        params.append(format_date(_coerce_date(until)))
    where = where_clause(clauses)
    params.append(limit)
    rows = conn.execute(
        f"{_EVENT_SELECT} {where} ORDER BY damage_events.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_event_dict(row) for row in rows]


def resolve_damage_event(
    conn: sqlite3.Connection,
    event_id: int,
    *,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Close a damage event once its paperwork is settled.

    Resolving does not move stock: quarantined units stay quarantined
    until an explicit quarantine release, and disposed units are gone.
    """
    event = get_damage_event(conn, event_id)
    if event["status"] != "open":
        raise StateError(f"damage event {event_id} is already {event['status']}")
    with db.transaction(conn):
        conn.execute(
            "UPDATE damage_events SET status = 'resolved', resolved_at = ?, "
            "resolution_note = ? WHERE id = ?",
            (now_ts(), optional_text(note, field="note", max_length=500), event_id),
        )
        _audit_damage(
            conn, actor, "resolve", event_id, {"lot": event["lot"], "qty": event["qty_units"]}
        )
    return get_damage_event(conn, event_id)
