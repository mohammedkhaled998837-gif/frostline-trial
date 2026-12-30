"""Expiry disposal: destroying unreserved stock of expired lots.

Split from :mod:`frostline.counts_expiry` at the disposal seam;
the public name is re-exported there so callers keep one import.
Disposal removes only unreserved units and requires an explicit
confirmation, because it destroys customer property.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db
from frostline.counts_common import adjust_stock_qty, record_movement
from frostline.counts_expiry_reports import _lot_stock_totals, _reserved_red_flags
from frostline.counts_lots import LOT_SELECT, audit_lot, lot_label
from frostline.errors import ValidationError
from frostline.validation import require_text


def dispose_expired(
    conn: sqlite3.Connection,
    *,
    confirm: bool = False,
    customer_code: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Destroy unreserved stock of expired lots. Requires confirmation.

    Reserved units are left untouched and reported; a lot left with
    no stock at all becomes ``depleted``.
    """
    if not confirm:
        raise ValidationError(
            "disposing of expired stock destroys customer property; "
            "pass confirm=True (CLI: --yes) to proceed"
        )
    clauses = ["lots.status = 'expired'"]
    params: list[object] = []
    if customer_code is not None:
        clauses.append("customers.code = ?")
        params.append(require_text(customer_code, field="customer code").upper())
    lots = conn.execute(
        f"{LOT_SELECT} WHERE {' AND '.join(clauses)} ORDER BY lots.id",
        params,
    ).fetchall()
    lot_reports: list[dict[str, Any]] = []
    units_disposed = 0
    with db.transaction(conn):
        for lot in lots:
            disposed = _dispose_lot_stock(conn, lot, actor=actor)
            total, reserved = _lot_stock_totals(conn, int(lot["id"]))
            if total == 0:
                conn.execute("UPDATE lots SET status = 'depleted' WHERE id = ?", (int(lot["id"]),))
            if disposed or reserved:
                lot_reports.append(
                    {
                        "lot_id": int(lot["id"]),
                        "lot": lot_label(lot),
                        "expiry_date": lot["expiry_date"],
                        "units_disposed": disposed,
                        "reserved_units_left": reserved,
                    }
                )
            units_disposed += disposed
            if disposed:
                audit_lot(
                    conn,
                    actor=actor,
                    action="expiry.dispose",
                    lot=lot,
                    detail={"units_disposed": disposed, "reserved_units_left": reserved},
                )
    return {
        "lots_processed": len(lot_reports),
        "units_disposed": units_disposed,
        "lots": lot_reports,
        "reserved_red_flags": _reserved_red_flags(conn),
    }


def _dispose_lot_stock(conn: sqlite3.Connection, lot: sqlite3.Row, *, actor: str | None) -> int:
    rows = conn.execute(
        "SELECT stock.*, locations.code AS location_code FROM stock "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE stock.lot_id = ? AND stock.qty_units > stock.reserved_units "
        "ORDER BY locations.code",
        (int(lot["id"]),),
    ).fetchall()
    disposed = 0
    for row in rows:
        qty = int(row["qty_units"]) - int(row["reserved_units"])
        adjust_stock_qty(
            conn,
            lot_id=int(lot["id"]),
            location_id=int(row["location_id"]),
            delta=-qty,
        )
        record_movement(
            conn,
            kind="dispose",
            lot_id=int(lot["id"]),
            qty_units=-qty,
            from_location_id=int(row["location_id"]),
            to_location_id=None,
            reference="expiry-disposal",
            actor=actor,
            note=f"expired {lot['expiry_date']}, disposed",
        )
        disposed += qty
    return disposed
