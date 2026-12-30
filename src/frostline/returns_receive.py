"""Return reading and receiving into quarantine.

Split out of :mod:`frostline.returns` (which owns authorization and
the shared row helpers) to keep both files focused. ``get_return``,
``list_returns``, and ``receive_return`` are re-exported from
``returns``, so callers may import them from either module.

Returned units are received into a quarantine location under a
dedicated lot (``<RMA number>-L<line id>``, status ``quarantine``)
so nothing comes back into sellable stock on trust; inspection in
:mod:`frostline.returns_inspection` dispositions them from there.
Partial receipts are allowed, every state check is re-read inside
the write transaction, and every stock change writes a signed
movement row, so ``verify_inventory`` reconciles return lots like
any other.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.counts_common import adjust_stock_qty
from frostline.errors import ConflictError, NotFoundError, ValidationError
from frostline.inventory_common import (
    ensure_capacity,
    ensure_location_writable,
    location_row,
    record_movement,
)
from frostline.returns import (
    RETURN_STATUSES,
    _line_rows,
    _refresh_status,
    _require_status,
    _return_dict,
    _return_row,
    audit_return,
)
from frostline.returns_schema import require_returns_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    require_choice,
    require_code,
    require_positive_int,
    where_clause,
)


def get_return(conn: sqlite3.Connection, number: str) -> dict[str, Any]:
    require_returns_schema(conn)
    return _return_dict(conn, _return_row(conn, number))


def list_returns(
    conn: sqlite3.Connection,
    *,
    customer_code: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_returns_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(customer_code, field="customer code"))
    if status is not None:
        clauses.append("r.status = ?")
        params.append(require_choice(status, RETURN_STATUSES, field="status"))
    where = where_clause(clauses)
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        "SELECT r.number FROM return_authorizations r "  # noqa: S608
        f"JOIN customers c ON c.id = r.customer_id {where} "
        "ORDER BY r.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_return_dict(conn, _return_row(conn, str(row["number"]))) for row in rows]


def _line_for_sku(conn: sqlite3.Connection, rma: sqlite3.Row, sku: str) -> sqlite3.Row:
    clean_sku = require_code(sku, field="sku")
    for row in _line_rows(conn, int(rma["id"])):
        if str(row["sku"]) == clean_sku:
            return row
    raise NotFoundError("return line", f"{rma['number']}:{clean_sku}")


def receive_return(
    conn: sqlite3.Connection,
    number: str,
    *,
    sku: str,
    qty: int,
    location_code: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """Receive returned units into quarantine; partial receipts allowed."""
    require_returns_schema(conn)
    clean_qty = require_positive_int(qty, field="qty")
    with db_module.transaction(conn):
        rma = _return_row(conn, number)
        _require_status(rma, ("authorized", "received"), "receive against")
        line = _line_for_sku(conn, rma, sku)
        outstanding = int(line["expected_qty"]) - int(line["received_qty"])
        if clean_qty > outstanding:
            raise ConflictError(
                f"return {rma['number']} line {line['sku']} expects "
                f"{line['expected_qty']} units and {line['received_qty']} are "
                f"already received; receiving {clean_qty} more would over-receive"
            )
        location = location_row(conn, location_code)
        if str(location["kind"]) != "quarantine":
            raise ValidationError(
                f"returned units must go to a quarantine location until "
                f"inspection; {location['code']} is a {location['kind']} location"
            )
        ensure_location_writable(location)
        ensure_capacity(conn, location, clean_qty)
        lot_id = line["lot_id"]
        if lot_id is None:
            cursor = conn.execute(
                "INSERT INTO lots (product_id, lot_code, expiry_date, received_at, "
                "status, created_at) VALUES (?, ?, '', ?, 'quarantine', ?)",
                (
                    line["product_id"],
                    f"{rma['number']}-L{line['id']}",
                    now_ts(),
                    now_ts(),
                ),
            )
            lot_id = int(cursor.lastrowid or 0)
        adjust_stock_qty(conn, lot_id=int(lot_id), location_id=int(location["id"]), delta=clean_qty)
        record_movement(
            conn,
            kind="return",
            lot_id=int(lot_id),
            qty_units=clean_qty,
            from_location_id=None,
            to_location_id=int(location["id"]),
            reference=str(rma["number"]),
            actor=actor,
            note=f"Returned under {rma['number']} line {line['sku']}, awaiting inspection",
        )
        conn.execute(
            "UPDATE return_lines SET received_qty = received_qty + ?, lot_id = ?, "
            "location_id = ? WHERE id = ?",
            (clean_qty, lot_id, location["id"], line["id"]),
        )
        if not rma["received_at"]:
            conn.execute(
                "UPDATE return_authorizations SET received_at = ? WHERE id = ?",
                (now_ts(), rma["id"]),
            )
        _refresh_status(conn, int(rma["id"]))
        audit_return(
            conn,
            actor,
            "receive",
            rma["number"],
            {"sku": str(line["sku"]), "qty": clean_qty, "location": location["code"]},
        )
        return _return_dict(conn, _return_row(conn, str(rma["number"])))
