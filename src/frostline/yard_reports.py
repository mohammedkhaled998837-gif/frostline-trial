"""Yard management: constants, presentation, lists, and reports.

The write lifecycle lives in :mod:`frostline.yard`; the vocabulary
(kinds and statuses) and row-to-dict presentation live in
:mod:`frostline.yard_reports_presentation` and are re-exported here.
This module owns read-only listing and the three operator reports:

- occupancy: spots by kind and status, how many are parked on, and
  reefer-plug occupancy in exact basis points, because plugs are the
  constraint that decides whether another reefer can be accepted;
- dwell: how long vehicles stay, both the ones parked right now
  (ageing against ``as_of``) and completed stays in a period, per
  carrier, so drop-trailer pools that never turn are visible;
- reefer: latest temperature check per parked reefer, excursions in
  a period, and parked reefers whose last check is stale or missing,
  because an unmonitored reefer is a load quietly warming up.

Basis points are floored integer arithmetic, ``None`` when the
denominator is zero rather than a fabricated zero. Dwell minutes are
whole minutes between stored UTC timestamps.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import ValidationError
from frostline.validation import (
    presented_page,
    require_choice,
    require_code,
    status_search_clauses,
)
from frostline.yard_reports_presentation import (
    DEFAULT_STALE_CHECK_MINUTES,
    REEFER_KINDS,
    SPOT_KINDS,
    SPOT_STATUSES,
    STAY_STATUSES,
    VEHICLE_KINDS,
    VEHICLE_STATUSES,
    Record,
    is_reefer,
    spot_accepts,
    spot_dict,
    stay_dict,
    vehicle_dict,
)
from frostline.yard_rows import _SPOT_SELECT, _VEHICLE_SELECT, spot_row, vehicle_row
from frostline.yard_rows import _STAY_SELECT as _STAY_SELECT  # noqa: PLC0414
from frostline.yard_rows import parked_stay_row as parked_stay_row  # noqa: PLC0414
from frostline.yard_schema import require_yard_schema


def get_spot(conn: sqlite3.Connection, code: str) -> Record:
    require_yard_schema(conn)
    return spot_dict(spot_row(conn, code))


def get_vehicle(conn: sqlite3.Connection, plate: str) -> Record:
    require_yard_schema(conn)
    return vehicle_dict(vehicle_row(conn, plate))


def list_spots(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    kind: str | None = None,
    search: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[Record]:
    require_yard_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=SPOT_STATUSES,
        field="spot status",
        search=search,
        search_columns=("s.code", "s.name"),
        status_column="s.status",
    )
    if kind is not None:
        clauses.append("s.kind = ?")
        params.append(require_choice(kind, SPOT_KINDS, field="spot kind"))
    return presented_page(
        conn,
        _SPOT_SELECT,
        clauses,
        params,
        order_by="s.code",
        limit=limit,
        offset=offset,
        present=spot_dict,
    )


def list_vehicles(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    kind: str | None = None,
    carrier_code: str | None = None,
    parked: bool | None = None,
    search: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[Record]:
    require_yard_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=VEHICLE_STATUSES,
        field="vehicle status",
        search=search,
        search_columns=("v.plate",),
        status_column="v.status",
    )
    if kind is not None:
        clauses.append("v.kind = ?")
        params.append(require_choice(kind, VEHICLE_KINDS, field="vehicle kind"))
    if carrier_code is not None:
        clauses.append("c.code = ?")
        params.append(require_code(carrier_code, field="carrier code"))
    if parked is not None:
        if not isinstance(parked, bool):
            raise ValidationError(f"parked must be true or false, got {parked!r}")
        clauses.append("st.id IS NOT NULL" if parked else "st.id IS NULL")
    return presented_page(
        conn,
        _VEHICLE_SELECT,
        clauses,
        params,
        order_by="v.plate",
        limit=limit,
        offset=offset,
        present=vehicle_dict,
    )


def list_stays(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    plate: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[Record]:
    require_yard_schema(conn)
    clauses, params = status_search_clauses(
        status=status,
        choices=STAY_STATUSES,
        field="stay status",
        search=None,
        search_columns=(),
        status_column="st.status",
    )
    if plate is not None:
        clauses.append("v.plate = ?")
        params.append(require_code(plate, field="plate"))
    return presented_page(
        conn,
        _STAY_SELECT,
        clauses,
        params,
        order_by="st.checked_in_at DESC, st.id DESC",
        limit=limit,
        offset=offset,
        present=stay_dict,
    )


from frostline.yard_analytics import (  # noqa: E402
    _bp,
    _period,
    dwell_report,
    occupancy_report,
    reefer_report,
)

__all__ = [
    "DEFAULT_STALE_CHECK_MINUTES",
    "REEFER_KINDS",
    "SPOT_KINDS",
    "SPOT_STATUSES",
    "STAY_STATUSES",
    "VEHICLE_KINDS",
    "VEHICLE_STATUSES",
    "Record",
    "_bp",
    "_period",
    "dwell_report",
    "get_spot",
    "get_vehicle",
    "is_reefer",
    "list_spots",
    "list_stays",
    "list_vehicles",
    "occupancy_report",
    "reefer_report",
    "spot_accepts",
    "spot_dict",
    "spot_row",
    "stay_dict",
    "vehicle_dict",
    "vehicle_row",
]
