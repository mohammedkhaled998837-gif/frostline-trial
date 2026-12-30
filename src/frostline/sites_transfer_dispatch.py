"""Transfer dispatch and draft cancellation.

Split out of :mod:`frostline.sites_transfers`, which re-exports
both so existing imports keep working. A site hold placed after
drafting blocks dispatch at either end. Dispatch takes stock out of
the source and writes the ``move`` ``-qty`` ledger rows; units then
sit in transit until arrival. Cancellation is draft-only — once a
truck has left, the goods exist somewhere and the record must say
where. Every guard runs inside the write transaction: checking
first and writing later would let a concurrent dispatch/cancel
commit in between and the loser would move stock twice from a
stale snapshot.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import StateError
from frostline.inventory_common import lot_row
from frostline.inventory_common_ledger import apply_stock_delta, record_movement
from frostline.sitehold import refuse_if_site_held
from frostline.sites_common import site_row_by_id
from frostline.sites_transfer_common import (
    audit_transfer,
    check_destination,
    check_lot,
    check_source,
    location_at_site,
    location_by_id,
)
from frostline.sites_transfer_reads import get_transfer, require_transfer, transfer_lines
from frostline.timeutil import now_ts


def dispatch_transfer(
    conn: sqlite3.Connection, reference: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Send a draft: stock leaves the source, units enter transit."""
    with db_module.transaction(conn):
        transfer = require_transfer(conn, reference)
        if transfer["status"] != "draft":
            raise StateError(
                f"transfer {transfer['reference']} is {transfer['status']}; "
                "only a draft can be dispatched"
            )
        from_site = site_row_by_id(conn, int(transfer["from_site_id"]))
        to_site = site_row_by_id(conn, int(transfer["to_site_id"]))
        for site, role in ((from_site, "source"), (to_site, "destination")):
            if site["status"] != "active":
                raise StateError(
                    f"{role} site {site['code']} is {site['status']}; dispatch refused"
                )
            refuse_if_site_held(conn, str(site["code"]))
        prepared = []
        planned_by_destination: dict[int, int] = {}
        for line in transfer_lines(conn, int(transfer["id"])):
            lot = lot_row(conn, int(line["lot_id"]))
            source = location_by_id(conn, int(line["from_location_id"]))
            destination = location_by_id(conn, int(line["to_location_id"]))
            location_at_site(conn, str(source["code"]), from_site, role="source")
            location_at_site(conn, str(destination["code"]), to_site, role="destination")
            check_lot(lot)
            check_source(conn, lot, source, int(line["qty_planned"]))
            destination_id = int(destination["id"])
            planned_by_destination[destination_id] = planned_by_destination.get(
                destination_id, 0
            ) + int(line["qty_planned"])
            check_destination(conn, lot, destination, planned_by_destination[destination_id])
            prepared.append((line, lot, source))
        for line, lot, source in prepared:
            qty = int(line["qty_planned"])
            apply_stock_delta(conn, int(lot["id"]), int(source["id"]), -qty)
            record_movement(
                conn,
                kind="move",
                lot_id=int(lot["id"]),
                qty_units=-qty,
                from_location_id=int(source["id"]),
                to_location_id=None,
                reference=str(transfer["reference"]),
                actor=actor,
                note=f"site transfer dispatch to {to_site['code']}",
            )
            conn.execute(
                "UPDATE site_transfer_lines SET qty_dispatched = ? WHERE id = ?",
                (qty, line["id"]),
            )
        conn.execute(
            "UPDATE site_transfers SET status = 'dispatched', dispatched_at = ? WHERE id = ?",
            (now_ts(), transfer["id"]),
        )
        audit_transfer(
            conn,
            actor,
            "dispatch",
            int(transfer["id"]),
            {
                "reference": transfer["reference"],
                "units": sum(int(line["qty_planned"]) for line, _, _ in prepared),
            },
        )
    return get_transfer(conn, str(transfer["reference"]))


def cancel_transfer(
    conn: sqlite3.Connection, reference: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Cancel a draft. Dispatched goods cannot be cancelled away."""
    with db_module.transaction(conn):
        transfer = require_transfer(conn, reference)
        if transfer["status"] != "draft":
            raise StateError(
                f"transfer {transfer['reference']} is {transfer['status']}; "
                "only a draft can be cancelled — dispatched units must be received"
            )
        conn.execute(
            "UPDATE site_transfers SET status = 'cancelled', closed_at = ? WHERE id = ?",
            (now_ts(), transfer["id"]),
        )
        audit_transfer(
            conn, actor, "cancel", int(transfer["id"]), {"reference": transfer["reference"]}
        )
    return get_transfer(conn, str(transfer["reference"]))
