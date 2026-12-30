"""Inter-site transfers: lot units moving between two sites.

Lifecycle: ``draft`` -> ``dispatched`` -> ``partially_received`` ->
``received``; ``cancelled`` only from draft — once a truck has
left, the goods exist somewhere and the record must say where. A
draft reserves nothing; dispatch takes stock out of the source,
arrival puts it into the destination, and between the two units are
in transit: in no location's stock, accounted on the lines.

Ledger: dispatch writes ``move`` ``-qty`` at the source; arrival
(:mod:`frostline.sites_arrivals`, re-exported here) writes the
matching positive rows — the canonical signed-delta convention, so
``verify_inventory`` reconciles at every step. Guards mirror the
warehouse and are re-checked at creation, dispatch, and arrival,
including the site-hold fence at both ends: a held site neither
sends nor receives.
Every guard runs inside the write transaction: checking first and
writing later would let a concurrent dispatch/cancel commit in
between and the loser would move stock twice from a stale snapshot.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.sitehold import refuse_if_site_held
from frostline.sites_arrivals import arrive_transfer
from frostline.sites_common import require_site
from frostline.sites_transfer_common import (
    audit_transfer,
    check_destination,
    check_lot,
    check_source,
    location_at_site,
    next_reference,
    resolve_lot,
)
from frostline.sites_transfer_reads import get_transfer
from frostline.timeutil import now_ts
from frostline.validation import optional_text, require_positive_int

__all__ = [
    "arrive_transfer",
    "cancel_transfer",
    "create_transfer",
    "dispatch_transfer",
]


def create_transfer(
    conn: sqlite3.Connection,
    *,
    from_site_code: str,
    to_site_code: str,
    lines: list[dict[str, Any]],
    reference: str = "",
    carrier: str = "",
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create a draft; nothing is reserved or moved yet.

    Each line names customer_code, sku, lot_code, from/to location
    codes, and qty. Duplicate lot+location lines merge.
    """
    clean_carrier = optional_text(carrier, field="carrier", max_length=100)
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        from_site = require_site(conn, from_site_code)
        to_site = require_site(conn, to_site_code)
        if int(from_site["id"]) == int(to_site["id"]):
            raise ValidationError("transfer source and destination sites must differ")
        for site, role in ((from_site, "source"), (to_site, "destination")):
            if site["status"] != "active":
                raise StateError(
                    f"{role} site {site['code']} is {site['status']}; "
                    "transfers need active sites at both ends"
                )
            refuse_if_site_held(conn, str(site["code"]))
        if not lines:
            raise ValidationError("a transfer needs at least one line")
        merged: dict[tuple[int, int, int], dict[str, Any]] = {}
        for raw in lines:
            lot = resolve_lot(conn, raw)
            source = location_at_site(
                conn, str(raw.get("from_location_code", "")), from_site, role="source"
            )
            destination = location_at_site(
                conn, str(raw.get("to_location_code", "")), to_site, role="destination"
            )
            qty = require_positive_int(raw.get("qty", 0), field="transfer quantity")
            check_lot(lot)
            key = (int(lot["id"]), int(source["id"]), int(destination["id"]))
            if key in merged:
                merged[key]["qty"] += qty
            else:
                merged[key] = {
                    "lot": lot,
                    "source": source,
                    "destination": destination,
                    "qty": qty,
                }
        planned_by_destination: dict[int, int] = {}
        for entry in merged.values():
            check_source(conn, entry["lot"], entry["source"], entry["qty"])
            # Capacity is cumulative across lines sharing a
            # destination: each line fitting alone is not enough.
            destination_id = int(entry["destination"]["id"])
            planned_by_destination[destination_id] = (
                planned_by_destination.get(destination_id, 0) + entry["qty"]
            )
            check_destination(
                conn,
                entry["lot"],
                entry["destination"],
                planned_by_destination[destination_id],
            )
        clean_reference = optional_text(reference, field="transfer reference", max_length=64)
        if clean_reference:
            clash = conn.execute(
                "SELECT id FROM site_transfers WHERE UPPER(reference) = ?",
                (clean_reference.upper(),),
            ).fetchone()
            if clash is not None:
                raise ConflictError(f"transfer reference {clean_reference} already exists")
        else:
            clean_reference = next_reference(conn)
        cursor = conn.execute(
            "INSERT INTO site_transfers (reference, from_site_id, to_site_id, status, "
            "carrier, note, created_at) VALUES (?, ?, ?, 'draft', ?, ?, ?)",
            (
                clean_reference,
                from_site["id"],
                to_site["id"],
                clean_carrier,
                clean_note,
                now_ts(),
            ),
        )
        transfer_id = int(cursor.lastrowid or 0)
        for entry in merged.values():
            conn.execute(
                "INSERT INTO site_transfer_lines (transfer_id, lot_id, from_location_id, "
                "to_location_id, qty_planned) VALUES (?, ?, ?, ?, ?)",
                (
                    transfer_id,
                    entry["lot"]["id"],
                    entry["source"]["id"],
                    entry["destination"]["id"],
                    entry["qty"],
                ),
            )
        audit_transfer(
            conn,
            actor,
            "create",
            transfer_id,
            {
                "reference": clean_reference,
                "from_site": from_site["code"],
                "to_site": to_site["code"],
                "lines": len(merged),
                "units": sum(entry["qty"] for entry in merged.values()),
            },
        )
    return get_transfer(conn, clean_reference)


from frostline.sites_transfer_dispatch import (  # noqa: E402
    cancel_transfer,
    dispatch_transfer,
)
