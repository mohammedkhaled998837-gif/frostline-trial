"""Workforce scheduling rota patterns: create, list, and retire.

Split from ``scheduling`` for size; assignments and roster entries
stay there, and ``scheduling`` re-exports these names so callers
see one scheduling module.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import ConflictError, ValidationError
from frostline.scheduling_common import (
    DAY_KINDS,
    MAX_CYCLE_DAYS,
    MAX_DURATION_MINUTES,
    PATTERN_STATUSES,
    pattern_record,
    require_pattern,
)
from frostline.scheduling_schema import require_scheduling_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    capped_limit,
    choice_clause,
    optional_text,
    presented_capped,
    require_choice,
    require_code,
    require_int_range,
    require_text,
)

_audit_pattern = audit.entity_recorder("scheduling_pattern", "scheduling.pattern")


def _clean_day(spec: object, *, index: int) -> dict[str, Any]:
    """Validate one pattern-day mapping from a service caller."""
    if not isinstance(spec, dict):
        raise ValidationError(f"pattern day {index} must be a mapping, got {spec!r}")
    kind = require_choice(spec.get("kind", "work"), DAY_KINDS, field=f"day {index} kind")
    if kind == "rest":
        return {
            "day_index": index,
            "kind": kind,
            "start_minute": 0,
            "duration_minutes": 0,
            "break_minutes": 0,
            "role": "",
        }
    start = require_int_range(
        spec.get("start_minute", 0),
        field=f"day {index} start minute",
        minimum=0,
        maximum=1439,
    )
    duration = require_int_range(
        spec.get("duration_minutes", 0),
        field=f"day {index} duration minutes",
        minimum=1,
        maximum=MAX_DURATION_MINUTES,
    )
    breaks = require_int_range(
        spec.get("break_minutes", 0),
        field=f"day {index} break minutes",
        minimum=0,
        maximum=MAX_DURATION_MINUTES,
    )
    if breaks >= duration:
        raise ValidationError(
            f"day {index} break minutes ({breaks}) must be less than "
            f"the duration ({duration} minutes)"
        )
    return {
        "day_index": index,
        "kind": kind,
        "start_minute": start,
        "duration_minutes": duration,
        "break_minutes": breaks,
        "role": optional_text(spec.get("role", ""), field=f"day {index} role", max_length=80),
    }


def create_pattern(
    conn: sqlite3.Connection,
    *,
    code: str,
    name: str,
    days: Sequence[dict[str, Any]],
    note: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Create an immutable rota pattern from its cycle of days.

    ``days`` is the whole cycle in order; its length is the cycle
    length. Each day is ``{"kind": "rest"}`` or a work day with
    ``start_minute`` (minutes after midnight UTC), ``duration_minutes``,
    optional ``break_minutes`` and ``role``.
    """
    require_scheduling_schema(conn)
    normalized = require_code(code, field="pattern code")
    clean_name = require_text(name, field="pattern name")
    clean_note = optional_text(note, field="note")
    if isinstance(days, (str, bytes)) or not isinstance(days, Sequence):
        raise ValidationError("pattern days must be a list of day mappings")
    if not 1 <= len(days) <= MAX_CYCLE_DAYS:
        raise ValidationError(
            f"a pattern cycle must be 1 to {MAX_CYCLE_DAYS} days, got {len(days)}"
        )
    cleaned = [_clean_day(spec, index=index) for index, spec in enumerate(days)]
    if all(day["kind"] == "rest" for day in cleaned):
        raise ValidationError("a pattern needs at least one work day in its cycle")
    with db_module.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM scheduling_patterns WHERE code = ?", (normalized,)
        ).fetchone()
        if existing is not None:
            raise ConflictError(f"pattern code {normalized} already exists")
        cursor = conn.execute(
            "INSERT INTO scheduling_patterns (code, name, cycle_days, status, "
            "note, created_at) VALUES (?, ?, ?, 'active', ?, ?)",
            (normalized, clean_name, len(cleaned), clean_note, now_ts()),
        )
        pattern_id = int(cursor.lastrowid or 0)
        for day in cleaned:
            conn.execute(
                "INSERT INTO scheduling_pattern_days (pattern_id, day_index, kind, "
                "start_minute, duration_minutes, break_minutes, role) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    pattern_id,
                    day["day_index"],
                    day["kind"],
                    day["start_minute"],
                    day["duration_minutes"],
                    day["break_minutes"],
                    day["role"],
                ),
            )
        _audit_pattern(
            conn, actor, "create", pattern_id, {"code": normalized, "cycle_days": len(cleaned)}
        )
        return pattern_record(conn, require_pattern(conn, normalized))


def get_pattern(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    require_scheduling_schema(conn)
    return pattern_record(conn, require_pattern(conn, code))


def list_patterns(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    require_scheduling_schema(conn)
    capped_limit(limit)
    clauses: list[str] = []
    params: list[object] = []
    choice_clause(clauses, params, "status", status, PATTERN_STATUSES, field="status")
    return presented_capped(
        conn,
        "SELECT * FROM scheduling_patterns",
        clauses,
        params,
        order_by="code",
        limit=limit,
        present=lambda row: pattern_record(conn, row),
    )


def retire_pattern(
    conn: sqlite3.Connection, code: str, *, actor: str | None = None
) -> dict[str, Any]:
    """Retire a pattern: no new assignments, no new roster entries.

    Entries already generated stand, and assignments already made
    keep their history; ending those is a separate decision.
    """
    require_scheduling_schema(conn)
    with db_module.transaction(conn):
        row = require_pattern(conn, code)
        if row["status"] == "retired":
            return pattern_record(conn, row)
        conn.execute(
            "UPDATE scheduling_patterns SET status = 'retired', retired_at = ? WHERE id = ?",
            (now_ts(), int(row["id"])),
        )
        _audit_pattern(conn, actor, "retire", int(row["id"]), {"code": row["code"]})
        return pattern_record(conn, require_pattern(conn, str(row["code"])))
