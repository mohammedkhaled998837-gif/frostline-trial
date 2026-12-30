"""Labour: workers and shifts, with exact shift pay.

Cold stores run on people as much as on compressors, so Frostline
keeps a small roster: workers with an hourly rate, the shifts they
work, and (in ``labour_tasks``) the jobs assigned against those
shifts. This module owns workers and shifts; reports live in
``labour_reports``.

Pay model (the one consistent set of semantics for this domain):

- A shift snapshots the worker's hourly rate when it is created, so
  a later pay rise never rewrites the cost of shifts already worked.
- Paid minutes are the shift duration minus unpaid break minutes.
  The first ``standard_minutes`` paid minutes are paid at the plain
  hourly rate; paid minutes beyond that are overtime, paid at
  ``overtime_multiplier_bps`` basis points of the rate (never below
  10000, plain time). Both values are site labour policy — set by
  law and contract, which differ by country and site — so the
  operator must state them explicitly when a shift is created;
  there are no built-in defaults. The stated values are stored on
  the shift, so its pay never changes if the site policy later does.
- Pay is computed in exact integer arithmetic and rounded **once**,
  half-up to whole cents, at the end::

      pay = round_half_up(rate_cents
                          * (standard_paid * 10000
                             + overtime_paid * multiplier_bps)
                          / (60 * 10000))

  No per-minute or per-component rounding, so a shift's pay never
  depends on how it is split into pieces.

Guards are judged inside the write transaction: a worker cannot hold
two overlapping shifts, suspended or departed workers cannot be
given new shifts, and a break cannot swallow the whole shift.
Shifts may be recorded after the fact (paper timesheets arrive
late), so past shifts are normal; a shift that starts in the future
is a roster entry and is equally normal.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, NotFoundError
from frostline.labour_schema import require_labour_schema
from frostline.money import format_money
from frostline.timeutil import now_ts
from frostline.validation import (
    add_filter,
    capped_limit,
    choice_clause,
    optional_text,
    require_code,
    require_int_range,
    require_text,
    where_clause,
)

WORKER_STATUSES = ("active", "suspended", "left")
MAX_SHIFT_MINUTES = 24 * 60
MAX_OVERTIME_MULTIPLIER_BPS = 100_000
# A roster rate above $10,000/hour is a typo (extra zeros), not a
# wage; capping it keeps shift pay and cost reports plausible.
MAX_HOURLY_RATE_CENTS = 1_000_000

_audit_worker = audit.entity_recorder("worker", "labour.worker")

__all__ = [
    "WORKER_STATUSES",
    "create_shift",
    "create_worker",
    "get_shift",
    "get_worker",
    "list_shifts",
    "list_workers",
    "require_worker",
    "set_worker_status",
    "shift_pay_cents",
    "update_worker",
    "worker_record",
]


def worker_record(row: sqlite3.Row) -> dict[str, Any]:
    """Present one worker row as an operator-facing record."""
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "name": row["name"],
        "role": row["role"],
        "hourly_rate_cents": int(row["hourly_rate_cents"]),
        "hourly_rate": format_money(int(row["hourly_rate_cents"])),
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
        "status_changed_at": row["status_changed_at"],
    }


def require_worker(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    """Fetch a worker by code or raise a typed not-found error."""
    normalized = require_code(code, field="worker code")
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM labour_workers WHERE code = ?", (normalized,)
    ).fetchone()
    if row is None:
        raise NotFoundError("worker", normalized)
    return row


def worker_filter(
    conn: sqlite3.Connection,
    clauses: list[str],
    params: list[object],
    worker_code: str | None,
) -> None:
    """Append the worker clause when a worker filter is given."""
    add_filter(
        clauses,
        params,
        "worker_id = ?",
        int(require_worker(conn, worker_code)["id"]) if worker_code is not None else None,
    )


def create_worker(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    role: str = "",
    hourly_rate_cents: int = 0,
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a worker, e.g. a picker on an hourly rate."""
    require_labour_schema(conn)
    normalized = require_code(code, field="worker code")
    clean_name = require_text(name, field="worker name")
    clean_role = optional_text(role, field="role", max_length=80)
    rate = require_int_range(
        hourly_rate_cents, field="hourly rate", minimum=0, maximum=MAX_HOURLY_RATE_CENTS
    )
    clean_note = optional_text(note, field="note")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM labour_workers WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"worker code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO labour_workers (code, name, role, hourly_rate_cents, "
            "status, note, created_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (normalized, clean_name, clean_role, rate, clean_note, now_ts()),
        )
        worker_id = int(cursor.lastrowid or 0)
        _audit_worker(
            conn,
            actor,
            "create",
            worker_id,
            {"code": normalized, "role": clean_role, "hourly_rate_cents": rate},
        )
        return worker_record(require_worker(conn, normalized))


def get_worker(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_labour_schema(conn)
    return worker_record(require_worker(conn, code))


def list_workers(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_labour_schema(conn)
    capped = capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "status", status, WORKER_STATUSES, field="status")
    where = where_clause(clauses)
    params.append(capped)
    rows = conn.execute(
        f"SELECT * FROM labour_workers {where} ORDER BY code LIMIT ?",  # noqa: S608
        params,
    ).fetchall()
    return [worker_record(row) for row in rows]


# Roster updates live in ``labour_worker_updates`` and shifts and
# shift pay in ``labour_shifts`` (split for size); re-exported here
# so callers see one labour module.
from frostline.labour_shifts import (  # noqa: E402
    create_shift,
    get_shift,
    list_shifts,
    shift_pay_cents,
)
from frostline.labour_shifts import shift_record as shift_record  # noqa: E402, PLC0414
from frostline.labour_worker_updates import (  # noqa: E402
    set_worker_status,
    update_worker,
)
