"""Exchangeable pallet tracking: types and the movement ledger.

Cold stores ship goods on pallets that belong to a pool (EUR, CHEP,
or a customer exchange scheme) and are worth real money, so every
pallet that crosses the dock is a ledger movement here. Stock and
customer balances are always computed from the ledger, never stored
as counters that can drift.

Balance model (the one consistent set of semantics for this domain):

- **Warehouse stock** of a type is the pallets physically on site and
  usable: ``received_in + returned - shipped_out - damaged - lost
  + repaired``, where damaged/lost only count movements with no
  customer (pallets written off at the warehouse). Stock can never
  go negative; shipping or writing off more than is on site is
  refused.
- **Customer balance** for a type is the pallets the customer owes
  the warehouse: ``shipped_out - returned - received_in - damaged
  - lost`` over that customer's movements. A positive balance means
  the customer holds warehouse pallets and must return them (or pay
  the deposit). A negative balance means the warehouse holds pallets
  the customer supplied and owes the customer pallets back; that is
  a normal state in exchange pools, so returns are never capped at
  the outstanding balance.
- **Repair pool** is ``damaged (no customer) - repaired``: pallets
  set aside at the warehouse awaiting repair. Repairing more than
  the pool holds is refused, and a lost pallet can never be
  repaired back into stock (if it turns up, record ``received_in``).
- Damage or loss **at a customer** (customer named) writes pallets
  off the customer's balance without touching warehouse stock, and
  cannot exceed what the customer currently owes. A reason is
  mandatory, and the write-off is terminal: the ledger is
  append-only, so no movement is ever edited or deleted; mistakes
  are corrected with a compensating movement.
- **Non-exchangeable** types (one-way or disposable pallets) are
  warehouse consumables: movements never name a customer, ``returned``
  does not apply, and no balance or deposit liability accrues. Their
  stock is still tracked so purchasing knows when to reorder.

Guards are judged inside the write transaction from the ledger as it
stands at insert time. A movement may be backdated (paper exchange
notes arrive late), which can make a historical replay dip negative
even when today's totals are fine; ``pallets_reports.verify_pallets``
replays the ledger chronologically and reports exactly that.
Balances, deposit liability, and aging live in ``pallets_reports``;
movement recording lives in ``pallets_movements`` and is re-exported
here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.catalog import require_customer
from frostline.pallets_common import (
    MOVEMENT_KINDS,
    REFERENCE_KINDS,
    TYPE_STATUSES,
    movement_record,
    require_type,
)
from frostline.pallets_schema import require_pallets_schema
from frostline.pallets_types import (
    create_pallet_type,
    get_pallet_type,
    list_pallet_types,
    retire_pallet_type,
    update_pallet_type,
)
from frostline.validation import require_choice, require_positive_int, where_clause

__all__ = [
    "MOVEMENT_KINDS",
    "REFERENCE_KINDS",
    "TYPE_STATUSES",
    "create_pallet_type",
    "get_pallet_type",
    "list_movements",
    "list_pallet_types",
    "record_movement",
    "retire_pallet_type",
    "update_pallet_type",
]


def list_movements(
    conn: sqlite3.Connection,
    *,
    type_code: str | None = None,
    customer_code: str | None = None,
    kind: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Ledger movements, newest first, optionally filtered."""
    require_pallets_schema(conn)
    clauses: list[str] = []
    params: list[object] = []
    if type_code is not None:
        clauses.append("t.code = ?")
        params.append(str(require_type(conn, type_code)["code"]))
    if customer_code is not None:
        clauses.append("c.code = ?")
        params.append(str(require_customer(conn, customer_code)["code"]))
    if kind is not None:
        clauses.append("m.kind = ?")
        params.append(require_choice(kind, MOVEMENT_KINDS, field="movement kind"))
    where = where_clause(clauses)
    params.append(require_positive_int(limit, field="limit"))
    rows = conn.execute(
        "SELECT m.*, t.code AS pallet_type_code, c.code AS customer_code "  # noqa: S608
        "FROM pallet_movements m "
        "JOIN pallet_types t ON t.id = m.pallet_type_id "
        "LEFT JOIN customers c ON c.id = m.customer_id "
        f"{where} ORDER BY m.occurred_at DESC, m.id DESC LIMIT ?",
        params,
    ).fetchall()
    return [movement_record(row) for row in rows]


# Movement recording lives in ``pallets_movements`` (split for
# size); re-exported here so callers see one pallets module.
from frostline.pallets_movements import (  # noqa: E402
    _require_open_customer as _require_open_customer,  # noqa: PLC0414
)
from frostline.pallets_movements import (  # noqa: E402
    _validate_movement_shape as _validate_movement_shape,  # noqa: PLC0414
)
from frostline.pallets_movements import record_movement  # noqa: E402
