"""Carrier dock appointments: doors, carriers, and the booking lifecycle.

An appointment books one door for one carrier over a UTC window:
``booked -> checked_in -> loading -> completed``, with ``booked ->
cancelled`` and ``booked -> no_show`` as the exits that never put a
truck on the door. A checked-in truck may also complete directly
(small loads are sometimes worked without a formal loading start),
but a loading truck must complete so departure and detention are
always recorded.

The door is held against overlaps by every appointment still in
``booked``, ``checked_in``, or ``loading``: two holding windows on
the same door may touch (one ends exactly when the next starts)
but never overlap. The check runs inside the booking transaction,
so two operators booking the same slot cannot both win. Door kind
must suit the appointment (inbound doors receive, outbound doors
ship, both doors do either), a door at a closed site takes no new
bookings, and neither do maintenance or retired doors or suspended
or closed carriers. A door blackout window
(:mod:`frostline.blackout`) also refuses bookings that overlap
it, checked in the same transaction; a database from before the
blackouts migration simply has no such windows.

Arrival variance is recorded honestly: check-in stamps the actual
arrival, and the minutes early or late against the window start
are derived, never edited. A no-show may only be declared once
the window has ended plus :data:`NO_SHOW_GRACE_MINUTES`, so a
carrier stuck in traffic keeps the benefit of the doubt until
then. Detention is settled at departure: minutes past the booked
window end times the rate stored on the appointment, exact cents,
no grace beyond the window the carrier booked.

Presentation and reports: :mod:`frostline.dock_reports`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.dock_registry import (
    create_carrier,
    create_door,
    set_carrier_status,
    set_door_status,
)
from frostline.dock_reports import (
    appointment_dict,
    appointment_row,
    carrier_dict,
    carrier_row,
    door_dict,
    door_row,
)
from frostline.dock_schema import require_dock_schema

__all__ = [
    "book_appointment",
    "cancel",
    "check_in",
    "complete",
    "create_carrier",
    "create_door",
    "get_appointment",
    "get_carrier",
    "get_door",
    "mark_no_show",
    "set_carrier_status",
    "set_door_status",
    "start_loading",
]

Record = dict[str, Any]


# Full-action form stays for the lifecycle module; booking uses the suffix form.
def _audit(
    conn: sqlite3.Connection, actor: str | None, action: str, number: str, detail: Record
) -> None:
    audit.record(conn, actor, action, "dock_appointment", number, detail)


def get_door(conn: sqlite3.Connection, code: str) -> Record:
    require_dock_schema(conn)
    return door_dict(door_row(conn, code))


def get_carrier(conn: sqlite3.Connection, code: str) -> Record:
    require_dock_schema(conn)
    return carrier_dict(carrier_row(conn, code))


def get_appointment(conn: sqlite3.Connection, number: str) -> Record:
    require_dock_schema(conn)
    return appointment_dict(appointment_row(conn, number))


# Booking lives in ``dock_booking`` (split for size);
# re-exported here so callers see one dock module.
from frostline.dock_booking import (  # noqa: E402,F401
    _DOOR_ACCEPTS,
    MAX_DETENTION_RATE_CENTS_PER_MINUTE,
    _audit_appointment,
    _check_bookable,
    _next_number,
    book_appointment,
)

# Lifecycle transitions live in ``dock_lifecycle`` (split for size);
# re-exported here so callers see one dock module.
from frostline.dock_lifecycle import (  # noqa: E402
    cancel,
    check_in,
    complete,
    mark_no_show,
    start_loading,
)
