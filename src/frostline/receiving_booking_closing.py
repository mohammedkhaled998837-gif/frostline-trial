"""Closing a receipt: completion (including short-close) and cancellation.

Split from :mod:`frostline.receiving_booking` (which owns booking,
line amendments, arrival, and starting to receive) so each module
stays reviewable; re-exported there so callers see one booking
module.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.receiving_core import (
    get_receipt,
    receipt_row,
    receipt_summary,
    require_status,
)
from frostline.timeutil import normalize_ts, now_ts
from frostline.validation import require_text

_audit = audit.entity_recorder("receipt", "receipt")


def _append_note(existing: str, label: str, note: str) -> str:
    addition = f"{label}: {require_text(note, field='note')}"
    return f"{existing} | {addition}" if existing else addition


def complete_receipt(
    conn: sqlite3.Connection,
    *,
    reference: str,
    short_close: bool = False,
    note: str = "",
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Complete a receipt once every line is fully counted.

    Lines still short block completion unless ``short_close`` is set
    with a note explaining the shortage; the note is kept on the
    receipt so the claim against the carrier has its evidence.
    """
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        require_status(receipt, ("receiving",), "complete")
        summary = receipt_summary(conn, receipt)
        if summary["line_count"] == 0:
            raise StateError(
                f"receipt {receipt['reference']} has no lines; add lines before completing"
            )
        short_lines = [line for line in summary["lines"] if int(line["short_qty"]) > 0]
        if short_lines and not short_close:
            details = ", ".join(
                f"{line['sku']} lot {line['lot_code']} short {line['short_qty']}"
                for line in short_lines
            )
            raise StateError(
                f"receipt {receipt['reference']} is not fully received: {details}; "
                "receive the rest or complete with short_close and a note"
            )
        if short_lines and not note.strip():
            raise ValidationError("short-closing a receipt requires a note explaining why")
        completed_at = normalize_ts(at, field="completed_at") if at else now_ts()
        new_note = str(receipt["note"])
        if note.strip():
            label = "Short-closed" if short_lines else "Completion note"
            new_note = _append_note(new_note, label, note)
        conn.execute(
            "UPDATE receipts SET status = 'completed', completed_at = ?, note = ? WHERE id = ?",
            (completed_at, new_note, int(receipt["id"])),
        )
        _audit(
            conn,
            actor,
            "complete",
            receipt["reference"],
            {"totals": summary["totals"], "short_closed": bool(short_lines)},
        )
    return get_receipt(conn, reference=reference)


def cancel_receipt(
    conn: sqlite3.Connection,
    *,
    reference: str,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Cancel a receipt before any units have landed.

    Once goods are received or reported damaged the receipt must be
    completed instead; see :mod:`frostline.receiving_core` for why
    reversal is not offered here.
    """
    with db_module.transaction(conn):
        receipt = receipt_row(conn, reference)
        require_status(receipt, ("expected", "arrived", "receiving"), "cancel")
        summary = receipt_summary(conn, receipt)
        if int(summary["totals"]["counted_qty"]) > 0:
            raise StateError(
                f"receipt {receipt['reference']} already has "
                f"{summary['totals']['counted_qty']} counted units and cannot be "
                "cancelled; complete it (short-close if needed) and handle the "
                "physical goods through inventory adjustment or return"
            )
        new_note = str(receipt["note"])
        if reason.strip():
            new_note = _append_note(new_note, "Cancelled", reason)
        conn.execute(
            "UPDATE receipts SET status = 'cancelled', note = ? WHERE id = ?",
            (new_note, int(receipt["id"])),
        )
        _audit(conn, actor, "cancel", receipt["reference"], {"reason": reason.strip()})
    return get_receipt(conn, reference=reference)
