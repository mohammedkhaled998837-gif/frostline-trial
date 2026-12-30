"""Claim lines: declaring and removing the spoiled units claimed.

Split from ``claims``: that module keeps claim creation, evidence,
and the policy/lifecycle re-exports, while the draft-only line
editing -- declaring damaged units against a damage event or lot,
with the double-recovery guard, and dropping a line again -- lives
here. ``claims`` re-exports these names, so existing imports keep
working.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.claims_common import (
    MAX_MONEY_CENTS,
    _audit,
    _claim_dict,
    _claim_row,
    require_str,
)
from frostline.claims_schema import require_claims_schema
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_int_range, require_positive_int


def _require_draft(row: sqlite3.Row, action: str) -> None:
    if row["status"] != "draft":
        raise StateError(
            f"claim {row['number']} is {row['status']}; lines can only {action} "
            "while the claim is a draft"
        )


def add_line(
    conn: sqlite3.Connection,
    number: str,
    *,
    qty_units: int,
    unit_value_cents: int,
    damage_event_id: int | None = None,
    lot_id: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Declare spoiled units on a draft claim at an exact unit value.

    A line links a damage event, a lot, or both (the lot is derived
    from the event when only the event is named, and must agree with
    it when both are). Units claimed against an event may not exceed
    the units that event recorded, and an event already carried by
    another live claim is refused outright.
    """
    require_claims_schema(conn)
    qty = require_int_range(qty_units, field="quantity", minimum=1, maximum=100_000_000)
    unit_value = require_int_range(
        unit_value_cents, field="unit value", minimum=0, maximum=MAX_MONEY_CENTS
    )
    if qty * unit_value > 2**62:
        raise ValidationError(
            f"line total {qty * unit_value} cents is implausibly large; "
            "check the quantity and unit value"
        )
    clean_event = (
        None
        if damage_event_id is None
        else require_positive_int(damage_event_id, field="damage event")
    )
    clean_lot = None if lot_id is None else require_positive_int(lot_id, field="lot")
    clean_note = optional_text(require_str(note, field="note"), field="note")
    if clean_event is None and clean_lot is None:
        raise ValidationError("a claim line must link a damage event, a lot, or both")
    with db.transaction(conn):
        claim = _claim_row(conn, number)
        _require_draft(claim, "be added")
        resolved_lot = clean_lot
        if clean_event is not None:
            event_id = clean_event
            event = conn.execute("SELECT * FROM damage_events WHERE id = ?", (event_id,)).fetchone()
            if event is None:
                raise NotFoundError("damage event", event_id)
            if resolved_lot is not None and int(event["lot_id"]) != resolved_lot:
                raise ValidationError(
                    f"damage event {event_id} belongs to lot {event['lot_id']}, "
                    f"not lot {resolved_lot}"
                )
            resolved_lot = int(event["lot_id"])
            other = conn.execute(
                "SELECT c.number AS number, c.status AS status "
                "FROM insurance_claim_lines l "
                "JOIN insurance_claims c ON c.id = l.claim_id "
                "WHERE l.damage_event_id = ? AND c.id <> ? AND c.status <> 'denied' "
                "LIMIT 1",
                (event_id, int(claim["id"])),
            ).fetchone()
            if other is not None:
                raise ConflictError(
                    f"damage event {event_id} is already claimed on "
                    f"{other['number']} ({other['status']}); the same loss "
                    "cannot be recovered twice"
                )
            already = conn.execute(
                "SELECT COALESCE(SUM(qty_units), 0) AS qty FROM insurance_claim_lines "
                "WHERE claim_id = ? AND damage_event_id = ?",
                (int(claim["id"]), event_id),
            ).fetchone()
            if int(already["qty"]) + qty > int(event["qty_units"]):
                raise ValidationError(
                    f"damage event {event_id} recorded {event['qty_units']} units; "
                    f"claiming {int(already['qty']) + qty} overstates the loss"
                )
        if resolved_lot is not None:
            lot = conn.execute("SELECT id FROM lots WHERE id = ?", (resolved_lot,)).fetchone()
            if lot is None:
                raise NotFoundError("lot", resolved_lot)
        conn.execute(
            "INSERT INTO insurance_claim_lines (claim_id, damage_event_id, lot_id, "
            "qty_units, unit_value_cents, note) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(claim["id"]),
                clean_event,
                resolved_lot,
                qty,
                unit_value,
                clean_note,
            ),
        )
        conn.execute(
            "UPDATE insurance_claims SET updated_at = ? WHERE id = ?",
            (now_ts(), int(claim["id"])),
        )
        _audit(
            conn,
            actor,
            "claims.line.add",
            "insurance_claim",
            claim["number"],
            {
                "damage_event_id": clean_event,
                "lot_id": resolved_lot,
                "qty_units": qty,
                "unit_value_cents": unit_value,
            },
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))


def remove_line(
    conn: sqlite3.Connection, number: str, line_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Drop a line from a draft claim, freeing its damage event."""
    require_claims_schema(conn)
    clean_id = require_positive_int(line_id, field="line")
    with db.transaction(conn):
        claim = _claim_row(conn, number)
        _require_draft(claim, "be removed")
        cursor = conn.execute(
            "DELETE FROM insurance_claim_lines WHERE id = ? AND claim_id = ?",
            (clean_id, int(claim["id"])),
        )
        if cursor.rowcount == 0:
            raise NotFoundError("claim line", clean_id)
        conn.execute(
            "UPDATE insurance_claims SET updated_at = ? WHERE id = ?",
            (now_ts(), int(claim["id"])),
        )
        _audit(
            conn,
            actor,
            "claims.line.remove",
            "insurance_claim",
            claim["number"],
            {"line_id": clean_id},
        )
        return _claim_dict(conn, _claim_row(conn, str(claim["number"])))
