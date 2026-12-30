"""Dock registry: doors and carriers that appointments book against.

Doors optionally belong to a site and accept inbound, outbound, or
both kinds of appointment; carriers are the hauliers whose trucks
show up. Retiring a door and closing a carrier are terminal and
refused while appointments still hold them, so history never points
at a registry record that vanished mid-booking. The appointment
lifecycle itself lives in :mod:`frostline.dock`, which re-exports
these functions.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.dock_reports import (
    CARRIER_STATUSES,
    DOOR_KINDS,
    carrier_dict,
    carrier_row,
    door_dict,
    door_row,
)
from frostline.dock_schema import require_dock_schema
from frostline.errors import ConflictError, StateError
from frostline.sites_common import insert_coded_register, open_site_id
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_email,
    optional_text,
    require_choice,
    require_code,
    require_text,
)

Record = dict[str, Any]


_audit_door = audit.entity_recorder("dock_door", "dock.door")
_audit_carrier = audit.entity_recorder("dock_carrier", "dock.carrier")


def create_door(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str = "",
    site_code: str | None = None,
    kind: str = "both",
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Register a dock door, optionally at a site."""
    require_dock_schema(conn)
    cleaned = require_code(code, field="door code")
    cleaned_kind = require_choice(kind, DOOR_KINDS, field="door kind")
    with db_module.transaction(conn):
        site_id = open_site_id(conn, site_code, noun="doors")
        insert_coded_register(
            conn,
            "dock_doors",
            noun="dock door",
            code=cleaned,
            name=name,
            name_field="door name",
            site_id=site_id,
            kind=cleaned_kind,
            note=note,
        )
        _audit_door(
            conn, actor, "create", cleaned, {"kind": cleaned_kind, "site_code": site_code or ""}
        )
        return door_dict(door_row(conn, cleaned))


def set_door_status(
    conn: sqlite3.Connection,
    code: str,
    *,
    status: str,
    actor: str | None = None,
) -> Record:
    """Move a door between active, maintenance, and retired.

    Retiring is terminal and refused while appointments still hold
    the door; maintenance likewise cannot strand a truck that is
    checked in or loading, though future bookings may stay on the
    books and will simply fail check-in until the door returns.
    """
    require_dock_schema(conn)
    cleaned_status = require_choice(status, ("active", "maintenance", "retired"), field="status")
    with db_module.transaction(conn):
        door = door_row(conn, code)
        if cleaned_status == door["status"]:
            return door_dict(door)
        if door["status"] == "retired":
            raise StateError(f"dock door {door['code']} is retired and cannot change status")
        holding = conn.execute(
            "SELECT number, status FROM dock_appointments WHERE door_id = ? "
            "AND status IN ('booked', 'checked_in', 'loading') ORDER BY window_start",
            (int(door["id"]),),
        ).fetchall()
        if cleaned_status == "retired" and holding:
            raise StateError(
                f"dock door {door['code']} still holds {len(holding)} appointment(s) "
                f"(first {holding[0]['number']}); cancel or complete them before retiring"
            )
        on_door = [row for row in holding if row["status"] in ("checked_in", "loading")]
        if cleaned_status == "maintenance" and on_door:
            raise StateError(
                f"dock door {door['code']} has a truck on it ({on_door[0]['number']}); "
                "complete it before maintenance"
            )
        conn.execute(
            "UPDATE dock_doors SET status = ?, retired_at = ? WHERE id = ?",
            (
                cleaned_status,
                now_ts() if cleaned_status == "retired" else "",
                int(door["id"]),
            ),
        )
        _audit_door(
            conn, actor, "status", str(door["code"]), {"from": door["status"], "to": cleaned_status}
        )
        return door_dict(door_row(conn, str(door["code"])))


def create_carrier(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    contact_name: str | None = None,
    contact_email: str | None = None,
    contact_phone: str | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> Record:
    """Register a carrier that can book dock appointments."""
    require_dock_schema(conn)
    cleaned = require_code(code, field="carrier code")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM dock_carriers WHERE code = ?", (cleaned,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"carrier {cleaned} already exists")
        conn.execute(
            "INSERT INTO dock_carriers (code, name, contact_name, contact_email, "
            "contact_phone, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                require_text(name, field="carrier name"),
                optional_text(contact_name, field="contact name"),
                optional_email(contact_email, field="contact email"),
                optional_text(contact_phone, field="contact phone", max_length=40),
                optional_text(note, field="note"),
                now_ts(),
            ),
        )
        _audit_carrier(conn, actor, "create", cleaned, {"name": name})
        return carrier_dict(carrier_row(conn, cleaned))


def set_carrier_status(
    conn: sqlite3.Connection,
    code: str,
    *,
    status: str,
    actor: str | None = None,
) -> Record:
    """Suspend, reactivate, or close a carrier.

    Closing is terminal and refused while the carrier still holds
    appointments; suspension blocks new bookings but lets trucks
    already booked arrive and finish.
    """
    require_dock_schema(conn)
    cleaned_status = require_choice(status, CARRIER_STATUSES, field="status")
    with db_module.transaction(conn):
        carrier = carrier_row(conn, code)
        if cleaned_status == carrier["status"]:
            return carrier_dict(carrier)
        if carrier["status"] == "closed":
            raise StateError(f"carrier {carrier['code']} is closed and cannot change status")
        if cleaned_status == "closed":
            holding = conn.execute(
                "SELECT number FROM dock_appointments WHERE carrier_id = ? "
                "AND status IN ('booked', 'checked_in', 'loading') ORDER BY window_start",
                (int(carrier["id"]),),
            ).fetchall()
            if holding:
                raise StateError(
                    f"carrier {carrier['code']} still holds {len(holding)} appointment(s) "
                    f"(first {holding[0]['number']}); cancel or complete them before closing"
                )
        conn.execute(
            "UPDATE dock_carriers SET status = ?, closed_at = ? WHERE id = ?",
            (
                cleaned_status,
                now_ts() if cleaned_status == "closed" else "",
                int(carrier["id"]),
            ),
        )
        _audit_carrier(
            conn,
            actor,
            "status",
            str(carrier["code"]),
            {"from": carrier["status"], "to": cleaned_status},
        )
        return carrier_dict(carrier_row(conn, str(carrier["code"])))
