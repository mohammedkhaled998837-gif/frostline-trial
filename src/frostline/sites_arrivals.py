"""Transfer arrivals: goods landing at the destination site.

Partial arrivals accumulate; the transfer closes as ``received``
when every unit is accounted for, or with ``close=True``, booking
the rest as short. Arrival writes ``move`` ``+received`` at the
destination and ``+damaged`` at quarantine when given — the
canonical signed-delta convention, so ``verify_inventory``
reconciles at every step. Damaged units with no quarantine location
and units closed as short never re-enter stock; both stay on the
line/audit trail, and damaged arrivals raise a damage event. A
site hold on the destination blocks arrival until released.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import db as db_module
from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.inventory_common import (
    ensure_capacity,
    ensure_location_writable,
    lot_row,
)
from frostline.sitehold import refuse_if_site_held
from frostline.sites_common import site_row_by_id
from frostline.sites_reports import (
    get_transfer,
    require_transfer,
    transfer_lines,
    transfer_remaining,
)
from frostline.sites_transfer_common import (
    audit_transfer,
    check_destination,
    check_lot,
    location_at_site,
    location_by_id,
)
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_non_negative_int,
    require_positive_int,
)


def _prepare_arrivals(
    conn: sqlite3.Connection,
    transfer: sqlite3.Row,
    to_site: sqlite3.Row,
    arrivals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    lines = {int(line["id"]): line for line in transfer_lines(conn, int(transfer["id"]))}
    prepared: list[dict[str, Any]] = []
    seen: set[int] = set()
    # Capacity accumulates across lines landing in one location:
    # each line fitting alone does not mean the shipment fits.
    planned_by_location: dict[int, int] = {}
    for raw in arrivals:
        line_id = require_positive_int(raw.get("line_id", 0), field="line id")
        if line_id in seen:
            raise ValidationError(f"line {line_id} appears twice in one arrival")
        seen.add(line_id)
        line = lines.get(line_id)
        if line is None:
            raise NotFoundError("transfer line", line_id)
        received = require_non_negative_int(raw.get("qty_received", 0), field="received qty")
        damaged = require_non_negative_int(raw.get("qty_damaged", 0), field="damaged qty")
        if received + damaged == 0:
            raise ValidationError(f"line {line_id}: arrival of zero units records nothing")
        if received + damaged > transfer_remaining(line):
            raise ValidationError(
                f"line {line_id}: {received + damaged} units arriving but only "
                f"{transfer_remaining(line)} are in transit"
            )
        lot = lot_row(conn, int(line["lot_id"]))
        # A lot condemned or expired in transit must not land as
        # ordinary stock just because it was fine at dispatch.
        check_lot(lot)
        destination = location_by_id(conn, int(line["to_location_id"]))
        location_at_site(conn, str(destination["code"]), to_site, role="destination")
        quarantine = None
        quarantine_code = str(raw.get("quarantine_location_code", "") or "")
        if quarantine_code:
            # Validate a named quarantine location even when nothing
            # is damaged: silently ignoring a wrong code hides the
            # operator error until damage actually happens.
            quarantine = location_at_site(conn, quarantine_code, to_site, role="quarantine")
            if quarantine["kind"] != "quarantine":
                raise StateError(
                    f"location {quarantine['code']} is a {quarantine['kind']} location; "
                    "damaged arrivals need a quarantine location"
                )
            ensure_location_writable(quarantine)
            if damaged > 0:
                quarantine_id = int(quarantine["id"])
                planned_by_location[quarantine_id] = (
                    planned_by_location.get(quarantine_id, 0) + damaged
                )
                ensure_capacity(conn, quarantine, planned_by_location[quarantine_id])
        if received > 0:
            destination_id = int(destination["id"])
            planned_by_location[destination_id] = (
                planned_by_location.get(destination_id, 0) + received
            )
            check_destination(conn, lot, destination, planned_by_location[destination_id])
        prepared.append(
            {
                "line": line,
                "lot": lot,
                "destination": destination,
                "quarantine": quarantine,
                "received": received,
                "damaged": damaged,
            }
        )
    return prepared


def arrive_transfer(
    conn: sqlite3.Connection,
    reference: str,
    arrivals: list[dict[str, Any]],
    *,
    close: bool = False,
    damage_reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Record an arrival against a dispatched transfer.

    Each arrival names line_id, qty_received, and optionally
    qty_damaged plus quarantine_location_code (without one, damaged
    units are disposed). Partial arrivals accumulate; the transfer
    closes as ``received`` when every unit is accounted for, or with
    ``close=True``, booking the rest as short.
    """
    if not arrivals and not close:
        raise ValidationError("an arrival needs at least one line, or close=True")
    reason = optional_text(damage_reason, field="damage reason") or "damaged in transit"
    # Remaining-in-transit checks inside the transaction: two
    # concurrent arrivals checked against the same snapshot would
    # both land and stock would double-count the shipment.
    with db_module.transaction(conn):
        transfer = require_transfer(conn, reference)
        if transfer["status"] not in ("dispatched", "partially_received"):
            raise StateError(
                f"transfer {transfer['reference']} is {transfer['status']}; "
                "only dispatched units can arrive"
            )
        to_site = site_row_by_id(conn, int(transfer["to_site_id"]))
        if to_site["status"] == "closed":
            raise StateError(f"destination site {to_site['code']} is closed; arrival refused")
        refuse_if_site_held(conn, str(to_site["code"]))
        prepared = _prepare_arrivals(conn, transfer, to_site, arrivals)
        for entry in prepared:
            _apply_arrival(conn, transfer, entry, reason=reason, actor=actor)
        short_total = 0
        if close:
            for line in transfer_lines(conn, int(transfer["id"])):
                if transfer_remaining(line) > 0:
                    short_total += transfer_remaining(line)
                    conn.execute(
                        "UPDATE site_transfer_lines SET qty_short = qty_short + ? WHERE id = ?",
                        (transfer_remaining(line), line["id"]),
                    )
        still_out = sum(
            transfer_remaining(line) for line in transfer_lines(conn, int(transfer["id"]))
        )
        new_status = "received" if still_out == 0 else "partially_received"
        conn.execute(
            "UPDATE site_transfers SET status = ?, closed_at = ? WHERE id = ?",
            (new_status, now_ts() if still_out == 0 else "", transfer["id"]),
        )
        audit_transfer(
            conn,
            actor,
            "arrive",
            int(transfer["id"]),
            {
                "reference": transfer["reference"],
                "received": sum(entry["received"] for entry in prepared),
                "damaged": sum(entry["damaged"] for entry in prepared),
                "short": short_total,
                "status": new_status,
            },
        )
    return get_transfer(conn, str(transfer["reference"]))


# Landing/applying arrivals lives in ``sites_arrivals_apply`` (split
# for size); re-exported here so existing imports keep working.
from frostline.sites_arrivals_apply import _apply_arrival as _apply_arrival  # noqa: E402, PLC0414
from frostline.sites_arrivals_apply import _land as _land  # noqa: E402, PLC0414
