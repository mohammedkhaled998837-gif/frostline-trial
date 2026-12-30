"""Return inspection: dispositions, closing, and credit linkage.

Received return units sit in a quarantine lot (see
:mod:`frostline.returns`). Inspection dispositions them per line:
restock into a sibling ``-RST`` available lot with a future expiry,
keep in quarantine with a reason, or dispose with a ledger write-off
and a resolved damage event; the disposition appliers live in
:mod:`frostline.returns_disposition` and are re-exported here.
Closing requires every received unit to be dispositioned; units that
never arrived stay visible as the outstanding quantity. The
suggested credit (restocked value less the restocking fee) is
recomputed at inspection and closing, and the billing credit note
number is recorded once issued -- issuing credit itself remains
billing's job.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.returns import (
    DISPOSITIONS,
    _line_for_sku,
    _refresh_status,
    _require_status,
    _return_dict,
    _return_row,
    _suggested_credit,
    audit_return,
)
from frostline.returns_schema import require_returns_schema
from frostline.timeutil import parse_date, today_utc
from frostline.validation import (
    optional_text,
    require_choice,
    require_positive_int,
)


def _clean_inspection_inputs(
    disposition: str,
    qty: int,
    expiry_date: str | None,
    to_location_code: str | None,
    reason: str,
) -> tuple[str, int, str, str]:
    """Validate disposition inputs; return disposition, qty, expiry, reason."""
    clean_disposition = require_choice(disposition, DISPOSITIONS, field="disposition")
    clean_qty = require_positive_int(qty, field="qty")
    clean_reason = optional_text(reason, field="reason", max_length=500)
    if clean_disposition in ("quarantine", "dispose") and not clean_reason:
        raise ValidationError(f"a reason is required to {clean_disposition} returned units")
    expiry = ""
    if clean_disposition == "restock":
        if not expiry_date or not expiry_date.strip():
            raise ValidationError("restocking requires an expiry_date for the returned units")
        parsed = parse_date(expiry_date, field="expiry_date")
        if parsed <= today_utc():
            raise ValidationError(
                f"expiry_date {parsed.isoformat()} is not in the future; "
                "expired returns cannot be restocked"
            )
        expiry = parsed.isoformat()
    elif expiry_date:
        raise ValidationError("expiry_date only applies to a restock disposition")
    if to_location_code and clean_disposition != "restock":
        raise ValidationError("to_location_code only applies to a restock disposition")
    return clean_disposition, clean_qty, expiry, clean_reason


def inspect_return(
    conn: sqlite3.Connection,
    number: str,
    *,
    sku: str,
    disposition: str,
    qty: int,
    expiry_date: str | None = None,
    to_location_code: str | None = None,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Disposition received units: restock, quarantine, or dispose."""
    require_returns_schema(conn)
    clean_disposition, clean_qty, expiry, clean_reason = _clean_inspection_inputs(
        disposition, qty, expiry_date, to_location_code, reason
    )
    with db_module.transaction(conn):
        rma = _return_row(conn, number)
        _require_status(rma, ("received", "inspected"), "inspect")
        line = _line_for_sku(conn, rma, sku)
        awaiting = int(line["received_qty"]) - (
            int(line["restocked_qty"]) + int(line["quarantined_qty"]) + int(line["disposed_qty"])
        )
        if awaiting == 0:
            raise StateError(
                f"return {rma['number']} line {line['sku']} has no received "
                "units awaiting inspection"
            )
        if clean_qty > awaiting:
            raise ConflictError(
                f"return {rma['number']} line {line['sku']} has {awaiting} "
                f"units awaiting inspection; cannot disposition {clean_qty}"
            )
        target: sqlite3.Row | None = None
        if clean_disposition == "quarantine":
            # Same presence proof as restock/dispose: units that left
            # the lot outside the RMA cannot be dispositioned on paper.
            _take_from_lot(conn, int(line["lot_id"]), clean_qty)
            conn.execute(
                "UPDATE return_lines SET quarantined_qty = quarantined_qty + ?, "
                "disposition_note = ? WHERE id = ?",
                (clean_qty, clean_reason, line["id"]),
            )
        elif clean_disposition == "restock":
            if to_location_code:
                target = _restock_target(conn, int(line["lot_id"]), to_location_code, clean_qty)
            _apply_restock(
                conn, rma, line, qty=clean_qty, expiry=expiry, target=target, actor=actor
            )
        else:
            _apply_dispose(conn, rma, line, qty=clean_qty, reason=clean_reason, actor=actor)
        status = _refresh_status(conn, int(rma["id"]))
        credit = _suggested_credit(conn, rma)
        conn.execute(
            "UPDATE return_authorizations SET suggested_credit_cents = ? WHERE id = ?",
            (credit["suggested_credit_cents"], rma["id"]),
        )
        audit_return(
            conn,
            actor,
            "inspect",
            rma["number"],
            {
                "sku": str(line["sku"]),
                "disposition": clean_disposition,
                "qty": clean_qty,
                "expiry_date": expiry,
                "to_location": str(target["code"]) if target is not None else "",
                "reason": clean_reason,
                "status": status,
            },
        )
        return _return_dict(conn, _return_row(conn, str(rma["number"])))


from frostline.returns_closure import (  # noqa: E402
    cancel_return,
    close_return,
    record_credit_note,
)
from frostline.returns_disposition import (  # noqa: E402
    _apply_dispose,
    _apply_restock,
    _restock_lot,  # noqa: F401
    _restock_target,
    _take_from_lot,
)

__all__ = [
    "cancel_return",
    "close_return",
    "inspect_return",
    "record_credit_note",
]
