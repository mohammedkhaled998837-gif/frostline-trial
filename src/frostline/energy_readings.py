"""Cumulative meter readings and period consumption.

Split from :mod:`frostline.energy` (which owns the meter registry
and re-exports these functions) so each module stays reviewable.
Readings are cumulative dial values in exact integer milli-kWh;
consumption over a period is integer subtraction of dial segments,
with ``reset``/``replacement`` readings establishing a new baseline
instead of contributing consumption themselves.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from frostline import db as db_module
from frostline.energy import (
    READING_KINDS,
    Connection,
    Record,
    _audit,
    _limit,
    format_kwh,
    meter_row,
    parse_period,
)
from frostline.energy_schema import require_energy_schema
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.render import row_to_dict
from frostline.timeutil import format_date, now_ts, require_not_future
from frostline.validation import (
    actor_name,
    optional_text,
    require_choice,
    require_non_negative_int,
)


def _reading_dict(row: sqlite3.Row) -> Record:
    record = row_to_dict(row)
    record["cumulative_kwh"] = format_kwh(int(row["cumulative_milli_kwh"]))
    return record


def record_reading(
    conn: Connection,
    meter_code: str,
    *,
    cumulative_milli_kwh: int,
    read_at: str | None = None,
    reading_kind: str = "normal",
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Record one cumulative dial reading with monotonic guards.

    Re-recording the identical reading at the same timestamp is an
    idempotent no-op (handheld retries happen); the same timestamp
    with a different value or kind is a conflict. Checks run inside
    the write transaction so two writers cannot both pass the
    monotonic guard against the same predecessor.
    """
    require_energy_schema(conn)
    cumulative = require_non_negative_int(cumulative_milli_kwh, field="cumulative milli-kWh")
    kind = require_choice(reading_kind, READING_KINDS, field="reading kind")
    moment = require_not_future(read_at, field="read at") if read_at else now_ts()
    clean_note = optional_text(note, field="note")
    who = actor_name(actor)
    with db_module.transaction(conn):
        meter = meter_row(conn, meter_code)
        meter_id = int(meter["id"])
        same = conn.execute(
            "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at = ?",
            (meter_id, moment),
        ).fetchone()
        if same is not None:
            if int(same["cumulative_milli_kwh"]) == cumulative and same["reading_kind"] == kind:
                return _reading_dict(same)
            raise ConflictError(
                f"meter {meter['code']} already has a different reading at {moment}"
            )
        if meter["status"] == "retired":
            raise StateError(
                f"meter {meter['code']} is retired; record the final reading "
                "before retiring, or register the replacement meter"
            )
        previous = conn.execute(
            "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at < ? "
            "ORDER BY read_at DESC, id DESC LIMIT 1",
            (meter_id, moment),
        ).fetchone()
        following = conn.execute(
            "SELECT * FROM energy_meter_readings WHERE meter_id = ? AND read_at > ? "
            "ORDER BY read_at ASC, id ASC LIMIT 1",
            (meter_id, moment),
        ).fetchone()
        if (
            kind == "normal"
            and previous is not None
            and cumulative < int(previous["cumulative_milli_kwh"])
        ):
            raise ValidationError(
                f"reading {format_kwh(cumulative)} kWh is below the previous "
                f"reading {format_kwh(int(previous['cumulative_milli_kwh']))} kWh "
                f"at {previous['read_at']}; use --kind reset or replacement "
                "if the dial was reset or the meter swapped"
            )
        if (
            following is not None
            and following["reading_kind"] == "normal"
            and int(following["cumulative_milli_kwh"]) < cumulative
        ):
            raise ValidationError(
                f"reading {format_kwh(cumulative)} kWh is above the next "
                f"reading {format_kwh(int(following['cumulative_milli_kwh']))} kWh "
                f"at {following['read_at']}"
            )
        cursor = conn.execute(
            "INSERT INTO energy_meter_readings (meter_id, read_at, "
            "cumulative_milli_kwh, reading_kind, note, actor, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (meter_id, moment, cumulative, kind, clean_note, who, now_ts()),
        )
        reading_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor,
            "energy.reading.create",
            reading_id,
            {
                "meter": str(meter["code"]),
                "read_at": moment,
                "cumulative_milli_kwh": cumulative,
                "kind": kind,
            },
        )
        row = conn.execute(
            "SELECT * FROM energy_meter_readings WHERE id = ?", (reading_id,)
        ).fetchone()
    return _reading_dict(row)


def list_readings(conn: Connection, meter_code: str, *, limit: int = 100) -> list[Record]:
    require_energy_schema(conn)
    meter = meter_row(conn, meter_code)
    rows = conn.execute(
        "SELECT * FROM energy_meter_readings WHERE meter_id = ? "
        "ORDER BY read_at DESC, id DESC LIMIT ?",
        (int(meter["id"]), _limit(limit)),
    ).fetchall()
    return [_reading_dict(row) for row in rows]


def consumption_between(readings: list[sqlite3.Row], start: date, end: date) -> Record:
    """Sum dial segments for a period from ordered reading rows.

    Pure helper shared by consumption, allocation, and efficiency so
    every report prices the same segments. ``readings`` must be one
    meter's rows ordered by ``read_at``.
    """
    start_ts = f"{format_date(start)}T00:00:00Z"
    closing_ts = f"{format_date(end + timedelta(days=1))}T00:00:00Z"
    baseline: sqlite3.Row | None = None
    for row in readings:
        if str(row["read_at"]) <= start_ts:
            baseline = row
        else:
            break
    in_period = [r for r in readings if start_ts < str(r["read_at"]) <= closing_ts]
    if baseline is None and in_period:
        baseline = in_period[0]
        in_period = in_period[1:]
    consumption = 0
    resets = 0
    previous = baseline
    last = baseline
    for row in in_period:
        if row["reading_kind"] in ("reset", "replacement"):
            resets += 1
        elif previous is not None:
            consumption += max(
                0, int(row["cumulative_milli_kwh"]) - int(previous["cumulative_milli_kwh"])
            )
        previous = row
        last = row
    complete = (
        baseline is not None
        and str(baseline["read_at"]) <= start_ts
        and last is not None
        and str(last["read_at"])[:10] >= format_date(end)
    )
    return {
        "consumption_milli_kwh": consumption,
        "consumption_kwh": format_kwh(consumption),
        "readings_used": (1 if baseline is not None else 0) + len(in_period),
        "resets": resets,
        "coverage_from": str(baseline["read_at"]) if baseline is not None else None,
        "coverage_to": str(last["read_at"]) if last is not None else None,
        "complete": complete,
    }


def meter_readings(conn: Connection, meter_id: int) -> list[sqlite3.Row]:
    """All readings for one meter, oldest first (report helper)."""
    return list(
        conn.execute(
            "SELECT * FROM energy_meter_readings WHERE meter_id = ? ORDER BY read_at ASC, id ASC",
            (meter_id,),
        )
    )


def meter_consumption(
    conn: Connection, meter_code: str, *, period_start: str, period_end: str
) -> Record:
    """Consumption of one meter over an inclusive date period."""
    require_energy_schema(conn)
    start, end = parse_period(period_start, period_end)
    meter = meter_row(conn, meter_code)
    result = consumption_between(meter_readings(conn, int(meter["id"])), start, end)
    return {
        "meter_code": str(meter["code"]),
        "scope": "chamber" if meter["chamber_id"] is not None else "site",
        "chamber_code": meter["chamber_code"],
        "site_code": meter["site_code"],
        "period_start": format_date(start),
        "period_end": format_date(end),
        "days": (end - start).days + 1,
        **result,
    }
