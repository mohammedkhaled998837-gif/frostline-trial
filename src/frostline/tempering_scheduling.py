"""Tempering job scheduling: committing lots to a chamber job.

Split from :mod:`frostline.tempering`, which re-exports
``schedule_job`` and the shared helpers below so existing imports
(including the lifecycle module's) keep working.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.chambers_common import chamber_row
from frostline.errors import InsufficientStockError, NotFoundError, StateError, ValidationError
from frostline.numbering import next_document_number
from frostline.tempering_reports import (
    DEFAULT_TOLERANCE_MILLI,
    JOB_KINDS,
    KIND_CHAMBERS,
    job_dict,
    job_row,
)
from frostline.tempering_schema import require_tempering_schema
from frostline.timeutil import format_ts, now_ts, parse_ts
from frostline.validation import (
    actor_name,
    format_temp,
    optional_text,
    require_choice,
    require_int_range,
    require_non_negative_int,
    require_positive_int,
    require_temp_milli,
)

# A tempering job is hours or days, never a year; the cap also keeps
# scheduled-end arithmetic far from timedelta overflow.
MAX_PLANNED_MINUTES = 366 * 24 * 60
# Tolerance beyond 10C would pass product nowhere near the target.
MAX_TOLERANCE_MILLI = 10_000

Record = dict[str, Any]

_audit_job = audit.entity_recorder("tempering_job", "tempering")


def _result(conn: sqlite3.Connection, number: str) -> Record:
    return job_dict(conn, job_row(conn, number))


def _next_job_number(conn: sqlite3.Connection) -> str:
    """Next ``JOB-YYYY-NNNN``, reconciled against numbers already issued."""
    return next_document_number(conn, prefix="JOB", table="tempering_jobs")


def _lot_position(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT l.id, l.lot_code, l.status, p.sku, p.customer_id, cu.code AS customer_code, "
        "COALESCE((SELECT SUM(qty_units - reserved_units) FROM stock "
        "WHERE lot_id = l.id), 0) AS available_units, "
        "COALESCE((SELECT SUM(jl.units) FROM tempering_job_lines jl "
        "JOIN tempering_jobs j ON j.id = jl.job_id "
        "WHERE jl.lot_id = l.id AND j.status IN ('scheduled', 'running')), 0) "
        "AS committed_units FROM lots l JOIN products p ON p.id = l.product_id "
        "JOIN customers cu ON cu.id = p.customer_id WHERE l.id = ?",
        (lot_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("lot", lot_id)
    return row  # type: ignore[no-any-return]


def _check_chamber_suits(chamber: sqlite3.Row, kind: str, target_milli: int) -> None:
    allowed = KIND_CHAMBERS[kind]
    if chamber["status"] != "active":
        raise StateError(
            f"chamber {chamber['code']} is {chamber['status']}; jobs need an active chamber"
        )
    if chamber["kind"] not in allowed:
        raise ValidationError(
            f"chamber {chamber['code']} is a {chamber['kind']} chamber; "
            f"{kind} jobs need a {' or '.join(allowed)} chamber"
        )
    band_min, band_max = int(chamber["temp_min_milli"]), int(chamber["temp_max_milli"])
    if kind == "blast_freeze":
        if target_milli >= 0:
            raise ValidationError(
                f"blast-freeze target core {format_temp(target_milli)} must be below 0.0C"
            )
        if band_min > target_milli:
            raise ValidationError(
                f"chamber {chamber['code']} only reaches {format_temp(band_min)}; "
                f"it cannot drive core temperature to {format_temp(target_milli)}"
            )
    elif not band_min <= target_milli <= band_max:
        raise ValidationError(
            f"temper target core {format_temp(target_milli)} is outside chamber "
            f"{chamber['code']}'s band {format_temp(band_min)} to {format_temp(band_max)}"
        )


def _require_int(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number, got {value!r}")
    return value


def schedule_job(
    conn: sqlite3.Connection,
    *,
    kind: str,
    chamber_code: str,
    lines: Sequence[tuple[int, int]],
    target_core_milli: int,
    planned_minutes: int,
    scheduled_start_at: str,
    rate_cents_per_unit_hour: int = 0,
    tolerance_milli: int | None = None,
    note: str = "",
    actor: str | None = None,
) -> Record:
    """Schedule a job, committing its lots' units.

    ``lines`` are ``(lot_id, units)`` pairs, all one customer's.
    Units already committed to open jobs cannot be promised again.
    """
    require_tempering_schema(conn)
    clean_kind = require_choice(kind, JOB_KINDS, field="job kind")
    clean_target = require_temp_milli(
        _require_int(target_core_milli, field="target core temperature"),
        field="target core temperature",
    )
    clean_planned = require_int_range(
        planned_minutes, field="planned minutes", minimum=1, maximum=MAX_PLANNED_MINUTES
    )
    clean_rate = require_non_negative_int(
        rate_cents_per_unit_hour, field="rate cents per unit-hour"
    )
    if tolerance_milli is None:
        clean_tolerance = DEFAULT_TOLERANCE_MILLI if clean_kind == "temper" else 0
    else:
        clean_tolerance = require_int_range(
            tolerance_milli, field="tolerance milli", minimum=0, maximum=MAX_TOLERANCE_MILLI
        )
    start_moment = parse_ts(scheduled_start_at, field="scheduled start at")
    scheduled_start = format_ts(start_moment)
    try:
        scheduled_end = format_ts(start_moment + timedelta(minutes=clean_planned))
    except OverflowError:
        raise ValidationError(
            "scheduled start plus planned minutes is beyond representable time"
        ) from None
    if not lines:
        raise ValidationError("a job needs at least one lot line")
    seen_lots: set[int] = set()
    clean_lines: list[tuple[int, int]] = []
    for lot_id, units in lines:
        clean_lot = require_positive_int(lot_id, field="lot id")
        if clean_lot in seen_lots:
            raise ValidationError(f"lot {clean_lot} appears twice; combine its units")
        seen_lots.add(clean_lot)
        clean_lines.append((clean_lot, require_positive_int(units, field="units")))
    with db_module.transaction(conn):
        chamber = chamber_row(conn, chamber_code)
        _check_chamber_suits(chamber, clean_kind, clean_target)
        customer_id: int | None = None
        customer_code = ""
        for lot_id, units in clean_lines:
            lot = _lot_position(conn, lot_id)
            if lot["status"] != "available":
                raise StateError(
                    f"lot {lot['lot_code']} is {lot['status']}; only available lots can be jobbed"
                )
            if customer_id is None:
                customer_id, customer_code = int(lot["customer_id"]), str(lot["customer_code"])
            elif int(lot["customer_id"]) != customer_id:
                raise ValidationError(
                    f"lot {lot['lot_code']} belongs to {lot['customer_code']}, not "
                    f"{customer_code}; a job serves one customer"
                )
            free_units = int(lot["available_units"]) - int(lot["committed_units"])
            if units > free_units:
                raise InsufficientStockError(
                    f"{lot['sku']} lot {lot['lot_code']}", units, max(0, free_units)
                )
        number = _next_job_number(conn)
        cursor = conn.execute(
            "INSERT INTO tempering_jobs (number, kind, chamber_id, customer_id, status, "
            "target_core_milli, tolerance_milli, planned_minutes, rate_cents_per_unit_hour, "
            "scheduled_start_at, scheduled_end_at, note, created_by, created_at) "
            "VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                clean_kind,
                chamber["id"],
                customer_id,
                clean_target,
                clean_tolerance,
                clean_planned,
                clean_rate,
                scheduled_start,
                scheduled_end,
                optional_text(note, field="note", max_length=2000),
                actor_name(actor),
                now_ts(),
            ),
        )
        job_id = int(cursor.lastrowid or 0)
        for lot_id, units in clean_lines:
            conn.execute(
                "INSERT INTO tempering_job_lines (job_id, lot_id, units) VALUES (?, ?, ?)",
                (job_id, lot_id, units),
            )
        _audit_job(
            conn,
            actor,
            "schedule",
            number,
            {
                "kind": clean_kind,
                "chamber_code": str(chamber["code"]),
                "customer_code": customer_code,
                "total_units": sum(units for _, units in clean_lines),
                "target_core_milli": clean_target,
                "scheduled_start_at": scheduled_start,
            },
        )
    return _result(conn, number)
