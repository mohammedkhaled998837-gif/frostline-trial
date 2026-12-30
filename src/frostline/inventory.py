"""Inventory: stock positions and the movement ledger.

Physical stock is tracked per lot (a batch of one product with one
expiry date; see :mod:`frostline.inventory_lots`) at each location.
Every quantity change writes a signed row to the ``movements`` ledger
in the same transaction as the stock update, so on-hand quantities can
always be recomputed from history and checked against the ``stock``
table (see ``verify_lot`` in :mod:`frostline.inventory_queries`).

Movement sign convention
------------------------
Each movement row is a signed delta to the on-hand quantity of exactly
one location:

- a positive ``qty_units`` adds stock at ``to_location_id``;
  ``from_location_id`` names the source when there is one (the inbound
  leg of a move) and is NULL for stock entering the warehouse;
- a negative ``qty_units`` removes stock at ``from_location_id``;
  ``to_location_id`` names the destination when there is one (the
  outbound leg of a move) and is NULL for stock leaving the warehouse.

A move therefore writes a pair of rows, ``-qty`` and ``+qty``, sharing
one reference. Adjustments write one row whose sign is the correction.
Reservations change ``reserved_units`` only: they are promises, not
physical movement, so they are audited but never enter the ledger.
Available units are always ``qty_units - reserved_units``.

The implementation is split by concern — lots
(:mod:`frostline.inventory_lots`), physical stock operations
(:mod:`frostline.inventory_stock`), reservations
(:mod:`frostline.inventory_reservations`), and read models
(:mod:`frostline.inventory_queries`) — and re-exported here so
callers have one inventory entry point.
"""

from __future__ import annotations

from frostline.inventory_lots import (
    create_lot,
    find_lot,
    get_lot,
    get_or_create_lot,
    list_lots,
    lot_detail,
    set_lot_status,
)
from frostline.inventory_queries import (
    customer_availability,
    expiry_report,
    list_movements,
    list_stock,
    location_stock,
    lot_stock,
    plan_fefo,
    product_availability,
    verify_inventory,
    verify_lot,
)
from frostline.inventory_reservations import release_units, reserve_units
from frostline.inventory_stock import add_stock, adjust_stock, move_stock, remove_stock

__all__ = [
    "add_stock",
    "adjust_stock",
    "create_lot",
    "customer_availability",
    "expiry_report",
    "find_lot",
    "get_lot",
    "get_or_create_lot",
    "list_lots",
    "list_movements",
    "list_stock",
    "location_stock",
    "lot_detail",
    "lot_stock",
    "move_stock",
    "plan_fefo",
    "product_availability",
    "release_units",
    "remove_stock",
    "reserve_units",
    "set_lot_status",
    "verify_inventory",
    "verify_lot",
]
