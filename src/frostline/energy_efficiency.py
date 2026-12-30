"""Energy efficiency: milli-kWh per unit-day by chamber and site.

Split from :mod:`frostline.energy_allocation` (which owns tariffs
and cost allocation) so each module stays reviewable. Ratios are
rounded half-up to whole milli-kWh; the underlying consumption and
unit-days are always reported beside them so the ratio can be
re-derived.
"""

from __future__ import annotations

from datetime import date, timedelta

from frostline.energy import (
    consumption_between,
    format_kwh,
    list_meters,
    meter_readings,
    parse_period,
)
from frostline.energy_allocation import Connection, Record, _unit_days
from frostline.energy_schema import require_energy_schema
from frostline.timeutil import format_date


def _ratio_milli(consumption_milli_kwh: int, unit_days: int) -> int | None:
    """Milli-kWh per unit-day, half-up; None with nothing stored."""
    if unit_days == 0:
        return None
    return (2 * consumption_milli_kwh + unit_days) // (2 * unit_days)


def _efficiency_row(
    conn: Connection,
    *,
    label: Record,
    meter_ids: list[int],
    chamber_ids: list[int],
    start: date,
    end: date,
) -> Record:
    days = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)

    def measure(period_start: date, period_end: date) -> tuple[int, int, bool]:
        milli = 0
        complete = bool(meter_ids)
        for meter_id in meter_ids:
            result = consumption_between(meter_readings(conn, meter_id), period_start, period_end)
            milli += int(result["consumption_milli_kwh"])
            complete = complete and bool(result["complete"])
        _customers, by_chamber = _unit_days(conn, period_start, period_end, chamber_ids)
        return milli, sum(by_chamber.values()), complete

    milli, unit_days, complete = measure(start, end)
    prev_milli, prev_unit_days, _prev_complete = measure(prev_start, prev_end)
    ratio = _ratio_milli(milli, unit_days)
    prev_ratio = _ratio_milli(prev_milli, prev_unit_days)
    delta = ratio - prev_ratio if ratio is not None and prev_ratio is not None else None
    delta_bp = (
        round(delta * 10_000 / prev_ratio)
        if delta is not None and prev_ratio not in (None, 0)
        else None
    )
    return {
        **label,
        "consumption_milli_kwh": milli,
        "consumption_kwh": format_kwh(milli),
        "unit_days": unit_days,
        "milli_kwh_per_unit_day": ratio,
        "complete": complete,
        "previous_period_start": format_date(prev_start),
        "previous_period_end": format_date(prev_end),
        "previous_consumption_milli_kwh": prev_milli,
        "previous_unit_days": prev_unit_days,
        "previous_milli_kwh_per_unit_day": prev_ratio,
        "delta_milli_kwh_per_unit_day": delta,
        "delta_basis_points": delta_bp,
    }


def efficiency_report(conn: Connection, *, period_start: str, period_end: str) -> Record:
    """Energy per unit-day by chamber, chamber kind, and site.

    Only metered chambers appear: an unmetered chamber has no
    consumption to divide, and inventing one from a site meter
    would misstate both. Site meters report at site level instead.
    """
    require_energy_schema(conn)
    start, end = parse_period(period_start, period_end)
    meters = list_meters(conn, limit=1000)
    chamber_meters: dict[int, list[int]] = {}
    site_meters: dict[int, list[int]] = {}
    for meter in meters:
        if meter["chamber_id"] is not None:
            chamber_meters.setdefault(int(meter["chamber_id"]), []).append(int(meter["id"]))
        else:
            site_meters.setdefault(int(meter["site_id"]), []).append(int(meter["id"]))
    chamber_rows: list[Record] = []
    kind_groups: dict[str, tuple[list[int], list[int]]] = {}
    for chamber_id, meter_ids in sorted(chamber_meters.items()):
        chamber = conn.execute(
            "SELECT id, code, kind, site_id FROM chambers WHERE id = ?", (chamber_id,)
        ).fetchone()
        chamber_rows.append(
            _efficiency_row(
                conn,
                label={"chamber_code": chamber["code"], "chamber_kind": chamber["kind"]},
                meter_ids=meter_ids,
                chamber_ids=[chamber_id],
                start=start,
                end=end,
            )
        )
        group = kind_groups.setdefault(str(chamber["kind"]), ([], []))
        group[0].extend(meter_ids)
        group[1].append(chamber_id)
    chamber_rows.sort(key=lambda row: str(row["chamber_code"]))
    kind_rows = [
        _efficiency_row(
            conn,
            label={"chamber_kind": kind},
            meter_ids=meter_ids,
            chamber_ids=chamber_ids,
            start=start,
            end=end,
        )
        for kind, (meter_ids, chamber_ids) in sorted(kind_groups.items())
    ]
    site_rows: list[Record] = []
    for site_id, meter_ids in sorted(site_meters.items()):
        site = conn.execute("SELECT id, code FROM sites WHERE id = ?", (site_id,)).fetchone()
        chamber_ids = [
            int(row["id"])
            for row in conn.execute(
                "SELECT id FROM chambers WHERE site_id = ? ORDER BY code", (site_id,)
            )
        ]
        site_rows.append(
            _efficiency_row(
                conn,
                label={"site_code": site["code"]},
                meter_ids=meter_ids,
                chamber_ids=chamber_ids,
                start=start,
                end=end,
            )
        )
    site_rows.sort(key=lambda row: str(row["site_code"]))
    return {
        "period_start": format_date(start),
        "period_end": format_date(end),
        "days": (end - start).days + 1,
        "chambers": chamber_rows,
        "kinds": kind_rows,
        "sites": site_rows,
    }
