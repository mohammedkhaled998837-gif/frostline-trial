"""Worker shifts and exact shift pay (split from labour)."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError, StateError, ValidationError
from frostline.labour import (
    MAX_OVERTIME_MULTIPLIER_BPS,
    MAX_SHIFT_MINUTES,
    require_worker,
    worker_filter,
)
from frostline.labour_schema import require_labour_schema
from frostline.money import format_money
from frostline.timeutil import minutes_between, normalize_ts, now_ts, parse_ts
from frostline.validation import (
    actor_name,
    add_filter,
    capped_limit,
    optional_text,
    require_int_range,
    require_non_negative_int,
    require_positive_int,
    where_clause,
)

_audit = audit.entity_recorder("shift", "labour.shift")


def shift_pay_cents(
    *,
    duration_minutes: int,
    break_minutes: int,
    standard_minutes: int,
    overtime_multiplier_bps: int,
    hourly_rate_cents: int,
) -> dict[str, int]:
    """Exact shift pay; see the module docstring for the rounding rule."""
    paid = duration_minutes - break_minutes
    standard_paid = min(paid, standard_minutes)
    overtime_paid = paid - standard_paid
    weighted = standard_paid * 10_000 + overtime_paid * overtime_multiplier_bps
    numerator = hourly_rate_cents * weighted
    denominator = 60 * 10_000
    pay = (numerator + denominator // 2) // denominator
    return {
        "paid_minutes": paid,
        "standard_minutes_paid": standard_paid,
        "overtime_minutes": overtime_paid,
        "pay_cents": pay,
    }


def shift_record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """Present one shift row with its computed pay breakdown."""
    duration = minutes_between(parse_ts(row["starts_at"]), parse_ts(row["ends_at"]))
    pay = shift_pay_cents(
        duration_minutes=duration,
        break_minutes=int(row["break_minutes"]),
        standard_minutes=int(row["standard_minutes"]),
        overtime_multiplier_bps=int(row["overtime_multiplier_bps"]),
        hourly_rate_cents=int(row["hourly_rate_cents"]),
    )
    worker = db_module.fetch_one(
        conn, "SELECT code, name FROM labour_workers WHERE id = ?", (int(row["worker_id"]),)
    )
    return {
        "id": int(row["id"]),
        "worker_code": worker["code"] if worker else "",
        "worker_name": worker["name"] if worker else "",
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "duration_minutes": duration,
        "break_minutes": int(row["break_minutes"]),
        "standard_minutes": int(row["standard_minutes"]),
        "overtime_multiplier_bps": int(row["overtime_multiplier_bps"]),
        "hourly_rate_cents": int(row["hourly_rate_cents"]),
        **pay,
        "pay": format_money(pay["pay_cents"]),
        "note": row["note"],
        "created_at": row["created_at"],
    }


def create_shift(
    conn: sqlite3.Connection,
    worker_code: str,
    *,
    starts_at: str,
    ends_at: str,
    standard_minutes: int,
    overtime_multiplier_bps: int,
    break_minutes: int = 0,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Roster one shift for an active worker, snapshotting their rate.

    ``standard_minutes`` and ``overtime_multiplier_bps`` are the
    site's labour policy and are required: working time and overtime
    premia are set by law and contract, so Frostline invents no
    default for either. The stated values are stored on the shift.
    """
    require_labour_schema(conn)
    start = normalize_ts(starts_at, field="shift start")
    end = normalize_ts(ends_at, field="shift end")
    duration = minutes_between(parse_ts(start), parse_ts(end))
    if duration <= 0:
        raise ValidationError("shift end must be after shift start")
    if duration > MAX_SHIFT_MINUTES:
        raise ValidationError(f"a shift cannot exceed {MAX_SHIFT_MINUTES} minutes, got {duration}")
    breaks = require_non_negative_int(break_minutes, field="break minutes")
    if breaks >= duration:
        raise ValidationError(
            f"break minutes ({breaks}) must be less than the shift duration ({duration} minutes)"
        )
    standard = require_int_range(
        standard_minutes,
        field="standard minutes",
        minimum=1,
        maximum=MAX_SHIFT_MINUTES,
    )
    multiplier = require_int_range(
        overtime_multiplier_bps,
        field="overtime multiplier",
        minimum=10_000,
        maximum=MAX_OVERTIME_MULTIPLIER_BPS,
    )
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        worker = require_worker(conn, worker_code)
        if worker["status"] != "active":
            raise StateError(
                f"worker {worker['code']} is {worker['status']} and cannot be given new shifts"
            )
        clash = db_module.fetch_one(
            conn,
            "SELECT id, starts_at, ends_at FROM labour_shifts "
            "WHERE worker_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at LIMIT 1",
            (int(worker["id"]), end, start),
        )
        if clash is not None:
            raise ConflictError(
                f"worker {worker['code']} already has shift {int(clash['id'])} "
                f"from {clash['starts_at']} to {clash['ends_at']} overlapping "
                "the requested window"
            )
        cursor = conn.execute(
            "INSERT INTO labour_shifts (worker_id, starts_at, ends_at, "
            "break_minutes, standard_minutes, overtime_multiplier_bps, "
            "hourly_rate_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(worker["id"]),
                start,
                end,
                breaks,
                standard,
                multiplier,
                int(worker["hourly_rate_cents"]),
                clean_note,
                now_ts(),
            ),
        )
        shift_id = int(cursor.lastrowid or 0)
        _audit(
            conn,
            actor_name(actor),
            "create",
            shift_id,
            {
                "worker_code": worker["code"],
                "starts_at": start,
                "ends_at": end,
                "break_minutes": breaks,
            },
        )
        row = conn.execute("SELECT * FROM labour_shifts WHERE id = ?", (shift_id,)).fetchone()
        return shift_record(conn, row)


def get_shift(conn: sqlite3.Connection, shift_id: int) -> dict[str, Any]:
    require_labour_schema(conn)
    clean_id = require_positive_int(shift_id, field="shift id")
    row = db_module.fetch_one(conn, "SELECT * FROM labour_shifts WHERE id = ?", (clean_id,))
    if row is None:
        raise NotFoundError("shift", clean_id)
    return shift_record(conn, row)


def list_shifts(
    conn: sqlite3.Connection,
    *,
    worker_code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Shifts starting in an optional window, oldest first."""
    require_labour_schema(conn)
    capped = capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    worker_filter(conn, clauses, params, worker_code)
    add_filter(
        clauses,
        params,
        "starts_at >= ?",
        normalize_ts(since, field="since") if since is not None else None,
    )
    add_filter(
        clauses,
        params,
        "starts_at <= ?",
        normalize_ts(until, field="until") if until is not None else None,
    )
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM labour_shifts {where} "  # noqa: S608
        "ORDER BY starts_at, id LIMIT ?",
        params,
    ).fetchall()
    return [shift_record(conn, row) for row in rows]
