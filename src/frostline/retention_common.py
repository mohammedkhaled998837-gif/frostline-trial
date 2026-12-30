"""Retention target allowlist and shared policy/count helpers.

Split from :mod:`frostline.retention` at the foundation seam: the
sweepable-target allowlist, input cleaning, cutoff arithmetic, and
the row presentation/counting helpers shared by policy writes,
reporting, and the sweep engine. ``retention`` re-exports these
names so callers keep one module to import.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from frostline.db import fetch_one
from frostline.errors import DatabaseError, ValidationError
from frostline.schema_common import existing_tables
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import require_choice, require_int_range

MAX_RETAIN_DAYS = 36500
MAX_BATCH_SIZE = 10000
MAX_BATCHES = 100000
POLICY_STATUSES = ("active", "paused")


@dataclass(frozen=True)
class _Target:
    name: str
    table: str
    ts_column: str
    deletable: bool
    guard: str = ""  # extra eligible predicate, table aliased ``t``
    join: str = ""
    join_table: str = ""


_TARGETS: tuple[_Target, ...] = (
    _Target("portal_access_log", "portal_access_log", "accessed_at", True),
    _Target(
        "webhook_delivery_attempts",
        "webhook_delivery_attempts",
        "attempted_at",
        True,
        guard="d.status IN ('delivered', 'failed')",
        # LEFT JOIN: orphan attempts count in the total but, with no
        # terminal delivery to judge them by, are never eligible.
        join="LEFT JOIN webhook_deliveries d ON d.id = t.delivery_id",
        join_table="webhook_deliveries",
    ),
    _Target("readings", "readings", "recorded_at", False),
)
TARGETS: tuple[str, ...] = tuple(target.name for target in _TARGETS)
_BY_NAME = {target.name: target for target in _TARGETS}


def _clean_target(value: str) -> _Target:
    return _BY_NAME[require_choice(value, TARGETS, field="target")]


def _clean_days(value: int) -> int:
    return require_int_range(value, field="retain_days", minimum=1, maximum=MAX_RETAIN_DAYS)


def _cutoff(at: str, retain_days: int) -> str:
    # format_ts does not zero-pad years below 1000 on every platform;
    # re-pad so the normalized moment parses back before subtracting.
    year, _, rest = at.partition("-")
    padded = f"{year.zfill(4)}-{rest}" if year.isdigit() else at
    try:
        return format_ts(parse_ts(padded, field="at") - timedelta(days=retain_days))
    except OverflowError:
        raise ValidationError(
            f"retain_days {retain_days} before {at} runs off the calendar"
        ) from None


def _canonical_ts(column: str) -> str:
    """SQL predicate: the stored UTC form, a real moment, nothing else.

    Lexical comparison alone would sweep rows whose timestamp is
    empty, a bare date, or an offset form that sorts before the
    cutoff while naming a moment after it. Only canonical rows are
    ever eligible; malformed evidence is kept, not deleted.
    """
    return (
        f"t.{column} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
        f"T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z' "
        f"AND strftime('%Y-%m-%dT%H:%M:%SZ', t.{column}) = t.{column}"
    )


def _policy_row(conn: sqlite3.Connection, target: str) -> sqlite3.Row | None:
    return fetch_one(conn, "SELECT * FROM retention_policies WHERE target = ?", (target,))


def _present(target: _Target, row: sqlite3.Row | None) -> dict[str, Any]:
    presented: dict[str, Any] = {
        "target": target.name,
        "table": target.table,
        "deletable": target.deletable,
        "archive_only": not target.deletable,
        "configured": row is not None,
        "retain_days": None,
        "status": None,
        "note": "",
        "created_at": "",
        "created_by": "",
        "updated_at": "",
        "updated_by": "",
    }
    if row is not None:
        presented.update(retain_days=int(row["retain_days"]))
        for field in ("status", "note", "created_at", "created_by", "updated_at", "updated_by"):
            presented[field] = str(row[field])
    return presented


def _counts(conn: sqlite3.Connection, target: _Target, cutoff: str) -> dict[str, Any]:
    """Row counts for one target; a missing table reports, never raises."""
    needed = (target.table, target.join_table) if target.join_table else (target.table,)
    if set(existing_tables(conn, needed)) != set(needed):
        return {"present": False, "total_rows": None, "eligible_rows": None, "oldest_at": None}
    guard = f" AND {target.guard}" if target.guard else ""
    canonical = _canonical_ts(target.ts_column)
    row = fetch_one(
        conn,
        f"SELECT COUNT(*) AS total, "  # noqa: S608
        f"MIN(CASE WHEN {canonical} THEN t.{target.ts_column} END) AS oldest, "
        f"SUM(CASE WHEN {canonical} AND t.{target.ts_column} < ?{guard} "
        f"THEN 1 ELSE 0 END) AS eligible "
        f"FROM {target.table} t {target.join}",
        (cutoff,),
    )
    if row is None:  # COUNT(*) always returns one row
        raise DatabaseError(f"retention count for {target.table} returned no row")
    oldest = str(row["oldest"]) if row["oldest"] is not None else None
    return {
        "present": True,
        "total_rows": int(row["total"]),
        "eligible_rows": int(row["eligible"] or 0),
        "oldest_at": oldest,
    }
