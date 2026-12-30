"""Yard operator reports: occupancy, dwell, and reefer monitoring.

Split from :mod:`frostline.yard_reports` (which owns the vocabulary,
presentation, and listing) so each module stays reviewable. Basis
points are floored integer arithmetic, ``None`` when the denominator
is zero rather than a fabricated zero. Dwell minutes are whole
minutes between stored UTC timestamps.
"""

from __future__ import annotations

import sqlite3

from frostline.errors import ValidationError
from frostline.timeutil import minutes_between, parse_ts, planned_moment
from frostline.validation import where_clause
from frostline.yard_reports import (
    _STAY_SELECT,
    DEFAULT_STALE_CHECK_MINUTES,
    SPOT_KINDS,
    Record,
    stay_dict,
)
from frostline.yard_schema import require_yard_schema


def _bp(part: int, whole: int) -> int | None:
    if whole <= 0:
        return None
    return part * 10_000 // whole


def occupancy_report(conn: sqlite3.Connection) -> Record:
    """Spot counts and occupancy, with reefer plugs broken out."""
    require_yard_schema(conn)
    rows = conn.execute(
        "SELECT s.kind, s.status, COUNT(*) AS spots, "
        "SUM(st.id IS NOT NULL) AS occupied "
        "FROM yard_spots s "
        "LEFT JOIN yard_stays st ON st.spot_id = s.id AND st.status = 'parked' "
        "GROUP BY s.kind, s.status"
    ).fetchall()
    by_kind: dict[str, Record] = {
        kind: {"kind": kind, "spots": 0, "active": 0, "occupied": 0, "free": 0}
        for kind in SPOT_KINDS
    }
    for row in rows:
        bucket = by_kind[str(row["kind"])]
        bucket["spots"] += int(row["spots"])
        bucket["occupied"] += int(row["occupied"] or 0)
        if row["status"] == "active":
            bucket["active"] += int(row["spots"])
    kinds = []
    for kind in SPOT_KINDS:
        bucket = by_kind[kind]
        bucket["free"] = int(bucket["active"]) - int(bucket["occupied"])
        bucket["occupancy_bp"] = _bp(int(bucket["occupied"]), int(bucket["active"]))
        kinds.append(bucket)
    plugs = by_kind["reefer_plug"]
    unplugged = conn.execute(
        "SELECT COUNT(*) AS n FROM yard_stays st "
        "JOIN yard_vehicles v ON v.id = st.vehicle_id "
        "JOIN yard_spots sp ON sp.id = st.spot_id "
        "WHERE st.status = 'parked' AND sp.kind <> 'reefer_plug' "
        "AND v.kind IN ('reefer_trailer', 'reefer_container')"
    ).fetchone()
    return {
        "kinds": kinds,
        "spots": sum(int(k["spots"]) for k in kinds),
        "active_spots": sum(int(k["active"]) for k in kinds),
        "occupied_spots": sum(int(k["occupied"]) for k in kinds),
        "free_spots": sum(int(k["free"]) for k in kinds),
        "plug_spots": plugs["active"],
        "plugs_occupied": plugs["occupied"],
        "plugs_free": plugs["free"],
        "plug_occupancy_bp": plugs["occupancy_bp"],
        "reefers_unplugged": int(unplugged["n"]),
    }


# The shared optional-moment guard, under the name this domain uses.
_moment_arg = planned_moment


def _period(since: str | None, until: str | None) -> tuple[str, str]:
    start = _moment_arg(since, field="since")
    end = _moment_arg(until, field="until")
    if start and end and end < start:
        raise ValidationError(f"until {end} is before since {start}")
    return start, end


def dwell_report(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    as_of: str | None = None,
) -> Record:
    """Parked ageing now plus completed-stay dwell in a period."""
    require_yard_schema(conn)
    start, end = _period(since, until)
    moment = _moment_arg(as_of, field="as_of")
    parked_rows = conn.execute(
        _STAY_SELECT + " WHERE st.status = 'parked' ORDER BY st.checked_in_at"
    ).fetchall()
    parked = [stay_dict(row, as_of=moment) for row in parked_rows]
    clauses = ["st.status = 'departed'"]
    params: list[object] = []
    if start:
        clauses.append("st.checked_out_at >= ?")
        params.append(start)
    if end:
        clauses.append("st.checked_out_at <= ?")
        params.append(end)
    departed_rows = conn.execute(
        f"{_STAY_SELECT} WHERE {' AND '.join(clauses)} ORDER BY st.checked_out_at",
        params,
    ).fetchall()
    departed = [stay_dict(row) for row in departed_rows]
    by_carrier: dict[str, Record] = {}
    for stay in departed:
        code = str(stay["carrier_code"]) or "(own fleet)"
        bucket = by_carrier.setdefault(
            code, {"carrier_code": code, "stays": 0, "total_minutes": 0, "max_minutes": 0}
        )
        minutes = int(stay["dwell_minutes"] or 0)
        bucket["stays"] += 1
        bucket["total_minutes"] += minutes
        bucket["max_minutes"] = max(int(bucket["max_minutes"]), minutes)
    carriers = []
    for code in sorted(by_carrier):
        bucket = by_carrier[code]
        bucket["avg_minutes"] = int(bucket["total_minutes"]) // int(bucket["stays"])
        carriers.append(bucket)
    total = sum(int(s["dwell_minutes"] or 0) for s in departed)
    return {
        "as_of": moment,
        "parked": parked,
        "parked_count": len(parked),
        "departed_count": len(departed),
        "departed_total_minutes": total,
        "departed_avg_minutes": total // len(departed) if departed else None,
        "departed_max_minutes": max((int(s["dwell_minutes"] or 0) for s in departed), default=None),
        "by_carrier": carriers,
    }


def reefer_report(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    as_of: str | None = None,
    stale_minutes: int = DEFAULT_STALE_CHECK_MINUTES,
) -> Record:
    """Latest check per parked reefer, excursions, and stale checks."""
    require_yard_schema(conn)
    if isinstance(stale_minutes, bool) or not isinstance(stale_minutes, int) or stale_minutes < 0:
        raise ValidationError(
            f"stale minutes must be a non-negative whole number, got {stale_minutes!r}"
        )
    start, end = _period(since, until)
    moment = _moment_arg(as_of, field="as_of")
    rows = conn.execute(
        "SELECT v.plate, v.kind, sp.code AS spot_code, sp.kind AS spot_kind, "
        "st.checked_in_at, v.reefer_setpoint_milli, v.tolerance_milli, "
        "(SELECT MAX(tc.checked_at) FROM yard_temp_checks tc "
        " WHERE tc.stay_id = st.id) AS last_checked_at "
        "FROM yard_stays st "
        "JOIN yard_vehicles v ON v.id = st.vehicle_id "
        "JOIN yard_spots sp ON sp.id = st.spot_id "
        "WHERE st.status = 'parked' "
        "AND v.kind IN ('reefer_trailer', 'reefer_container') "
        "ORDER BY v.plate"
    ).fetchall()
    parked = []
    for row in rows:
        last = str(row["last_checked_at"] or "")
        reference = last or str(row["checked_in_at"])
        age = max(0, minutes_between(parse_ts(reference), parse_ts(moment))) if moment else None
        parked.append(
            {
                "plate": row["plate"],
                "kind": row["kind"],
                "spot_code": row["spot_code"],
                "plugged": row["spot_kind"] == "reefer_plug",
                "checked_in_at": row["checked_in_at"],
                "setpoint_milli": row["reefer_setpoint_milli"],
                "tolerance_milli": row["tolerance_milli"],
                "last_checked_at": last,
                "minutes_since_check": age if last else None,
                "stale": bool(moment) and age is not None and age > stale_minutes,
            }
        )
    clauses: list[str] = []
    params: list[object] = []
    if start:
        clauses.append("tc.checked_at >= ?")
        params.append(start)
    if end:
        clauses.append("tc.checked_at <= ?")
        params.append(end)
    where = where_clause(clauses)
    totals = conn.execute(
        "SELECT COUNT(*) AS checks, SUM(tc.excursion) AS excursions "  # noqa: S608
        f"FROM yard_temp_checks tc {where}",
        params,
    ).fetchone()
    checks = int(totals["checks"])
    excursions = int(totals["excursions"] or 0)
    return {
        "as_of": moment,
        "stale_minutes": stale_minutes,
        "parked_reefers": parked,
        "parked_count": len(parked),
        "stale_count": sum(1 for entry in parked if entry["stale"]),
        "checks": checks,
        "excursions": excursions,
        "excursion_bp": _bp(excursions, checks),
    }
