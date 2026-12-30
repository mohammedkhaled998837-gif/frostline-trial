"""Yard row lookup: shared selects and single-row fetches.

Split out of :mod:`frostline.yard_reports` for size. Every spot,
vehicle, and stay read joins the same neighbours (site, carrier,
parked stay, appointment) through these selects, so listing,
presentation, and the write lifecycle all see one row shape.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import NotFoundError
from frostline.validation import require_code

_SPOT_SELECT = (
    "SELECT s.*, si.code AS site_code, "
    "v.plate AS parked_plate, st.checked_in_at AS parked_since "
    "FROM yard_spots s LEFT JOIN sites si ON si.id = s.site_id "
    "LEFT JOIN yard_stays st ON st.spot_id = s.id AND st.status = 'parked' "
    "LEFT JOIN yard_vehicles v ON v.id = st.vehicle_id"
)
_VEHICLE_SELECT = (
    "SELECT v.*, c.code AS carrier_code, c.name AS carrier_name, "
    "sp.code AS spot_code, sp.kind AS spot_kind, "
    "st.id AS stay_id, st.checked_in_at AS parked_since, "
    "a.number AS appointment_number "
    "FROM yard_vehicles v "
    "LEFT JOIN dock_carriers c ON c.id = v.carrier_id "
    "LEFT JOIN yard_stays st ON st.vehicle_id = v.id AND st.status = 'parked' "
    "LEFT JOIN yard_spots sp ON sp.id = st.spot_id "
    "LEFT JOIN dock_appointments a ON a.id = st.appointment_id"
)
_STAY_SELECT = (
    "SELECT st.*, v.plate AS plate, v.kind AS vehicle_kind, "
    "c.code AS carrier_code, sp.code AS spot_code, sp.kind AS spot_kind, "
    "a.number AS appointment_number "
    "FROM yard_stays st "
    "JOIN yard_vehicles v ON v.id = st.vehicle_id "
    "LEFT JOIN dock_carriers c ON c.id = v.carrier_id "
    "JOIN yard_spots sp ON sp.id = st.spot_id "
    "LEFT JOIN dock_appointments a ON a.id = st.appointment_id"
)


def spot_row(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    cleaned = require_code(code, field="spot code")
    row = conn.execute(_SPOT_SELECT + " WHERE s.code = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("yard spot", cleaned)
    return row  # type: ignore[no-any-return]


def vehicle_row(conn: sqlite3.Connection, plate: str) -> sqlite3.Row:
    cleaned = require_code(plate, field="plate")
    row = conn.execute(_VEHICLE_SELECT + " WHERE v.plate = ?", (cleaned,)).fetchone()
    if row is None:
        raise NotFoundError("yard vehicle", cleaned)
    return row  # type: ignore[no-any-return]


def parked_stay_row(conn: sqlite3.Connection, vehicle_id: int) -> sqlite3.Row | None:
    return conn.execute(  # type: ignore[no-any-return]
        _STAY_SELECT + " WHERE st.vehicle_id = ? AND st.status = 'parked'",
        (vehicle_id,),
    ).fetchone()
