"""Expiry management: near-expiry warnings, sweeps, and disposal.

A lot is expired when its expiry date is strictly before today: goods
dated today may still ship today. The sweep is the daily job that
makes that rule physical — newly expired lots are marked ``expired``
and their unreserved units are moved into quarantine in the same
chamber, so no picker can reach them by accident. When no quarantine
location has room, the units are flagged in place and reported by
name instead of being silently left pickable-looking.

Reserved units on expired lots are never touched by the sweep. They
are promised to an order, and unpromising them is a customer-service
decision; the sweep reports them as red flags on every run until a
person deals with them. Disposal likewise removes only unreserved
units and requires an explicit confirmation, because it destroys
customer property.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from frostline import audit, db
from frostline.counts_common import find_quarantine_location, move_units
from frostline.counts_lots import LOT_SELECT, audit_lot, lot_label, resolve_location
from frostline.counts_reports import _coerce_date
from frostline.render import row_to_dict
from frostline.timeutil import format_date


def expiry_sweep(
    conn: sqlite3.Connection,
    *,
    as_of: str | date | None = None,
    move_to_quarantine: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Mark newly expired lots and quarantine their unreserved stock.

    Safe to run repeatedly: lots already marked expired are skipped,
    but reserved units on any expired lot are reported every time.
    With ``move_to_quarantine=False`` lots are only marked and
    reported, for sites that segregate expired goods by procedure
    rather than by location.
    """
    reference = _coerce_date(as_of)
    newly_expired = conn.execute(
        f"{LOT_SELECT} WHERE lots.expiry_date != '' AND lots.expiry_date < ? "
        "AND lots.status IN ('available', 'quarantine') ORDER BY lots.expiry_date, lots.id",
        (format_date(reference),),
    ).fetchall()
    lot_reports: list[dict[str, Any]] = []
    units_quarantined = 0
    units_flagged = 0
    with db.transaction(conn):
        for lot in newly_expired:
            moved, flagged, destinations = _quarantine_expired_lot(
                conn, lot, move_to_quarantine=move_to_quarantine, actor=actor
            )
            conn.execute("UPDATE lots SET status = 'expired' WHERE id = ?", (int(lot["id"]),))
            total, reserved = _lot_stock_totals(conn, int(lot["id"]))
            units_quarantined += moved
            units_flagged += flagged
            lot_reports.append(
                {
                    "lot_id": int(lot["id"]),
                    "lot": lot_label(lot),
                    "expiry_date": lot["expiry_date"],
                    "units": total,
                    "reserved_units": reserved,
                    "units_quarantined": moved,
                    "units_flagged_in_place": flagged,
                    "quarantine_locations": destinations,
                }
            )
            audit_lot(
                conn,
                actor=actor,
                action="expiry.sweep",
                lot=lot,
                detail={
                    "expiry_date": lot["expiry_date"],
                    "units_quarantined": moved,
                    "units_flagged_in_place": flagged,
                    "reserved_units": reserved,
                },
            )
        audit.record(
            conn,
            actor=actor,
            action="expiry.sweep.run",
            entity="expiry",
            entity_id=format_date(reference),
            detail={
                "lots_expired": len(lot_reports),
                "units_quarantined": units_quarantined,
                "units_flagged_in_place": units_flagged,
            },
        )
    return {
        "as_of": format_date(reference),
        "lots_expired": len(lot_reports),
        "units_quarantined": units_quarantined,
        "units_flagged_in_place": units_flagged,
        "lots": lot_reports,
        "reserved_red_flags": _reserved_red_flags(conn),
    }


def _quarantine_expired_lot(
    conn: sqlite3.Connection,
    lot: sqlite3.Row,
    *,
    move_to_quarantine: bool,
    actor: str | None,
) -> tuple[int, int, list[str]]:
    """Move one expired lot's unreserved units; return (moved, flagged, places)."""
    rows = conn.execute(
        "SELECT stock.*, locations.code AS location_code, "
        "locations.kind AS location_kind, locations.chamber_id AS chamber_id "
        "FROM stock JOIN locations ON locations.id = stock.location_id "
        "WHERE stock.lot_id = ? AND stock.qty_units > stock.reserved_units "
        "ORDER BY locations.code",
        (int(lot["id"]),),
    ).fetchall()
    moved = 0
    flagged = 0
    destinations: list[str] = []
    for row in rows:
        qty = int(row["qty_units"]) - int(row["reserved_units"])
        if str(row["location_kind"]) == "quarantine":
            moved += qty
            destinations.append(str(row["location_code"]))
            continue
        if not move_to_quarantine:
            flagged += qty
            continue
        target = find_quarantine_location(conn, chamber_id=int(row["chamber_id"]), qty=qty)
        if target is None:
            flagged += qty
            continue
        source = resolve_location(conn, str(row["location_code"]))
        move_units(
            conn,
            lot=lot,
            source=source,
            target=target,
            qty=qty,
            kind="move",
            reference="expiry-sweep",
            actor=actor,
            note=f"expired {lot['expiry_date']}, moved to quarantine",
        )
        moved += qty
        destinations.append(str(target["code"]))
    return moved, flagged, sorted(set(destinations))


def expired_stock(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All stock still held on expired lots, by location."""
    rows = conn.execute(
        "SELECT customers.code AS customer_code, products.sku AS sku, "
        "lots.id AS lot_id, lots.lot_code AS lot_code, "
        "lots.expiry_date AS expiry_date, locations.code AS location_code, "
        "locations.kind AS location_kind, stock.qty_units AS qty_units, "
        "stock.reserved_units AS reserved_units "
        "FROM stock "
        "JOIN lots ON lots.id = stock.lot_id "
        "JOIN products ON products.id = lots.product_id "
        "JOIN customers ON customers.id = products.customer_id "
        "JOIN locations ON locations.id = stock.location_id "
        "WHERE lots.status = 'expired' AND stock.qty_units > 0 "
        "ORDER BY lots.expiry_date, customers.code, products.sku, locations.code"
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        entry = row_to_dict(row)
        entry["lot"] = f"{row['customer_code']}:{row['sku']}:{row['lot_code']}"
        result.append(entry)
    return result


# Near-expiry reporting lives in counts_expiry_reports and disposal
# in counts_expiry_disposal (split for size); re-exported here so
# callers see one expiry module.
from frostline.counts_expiry_disposal import _dispose_lot_stock as _dispose_lot_stock  # noqa: E402, PLC0414
from frostline.counts_expiry_disposal import dispose_expired as dispose_expired  # noqa: E402, PLC0414
from frostline.counts_expiry_reports import _lot_stock_totals as _lot_stock_totals  # noqa: E402, PLC0414
from frostline.counts_expiry_reports import _reserved_red_flags as _reserved_red_flags  # noqa: E402, PLC0414
from frostline.counts_expiry_reports import near_expiry as near_expiry  # noqa: E402, PLC0414
