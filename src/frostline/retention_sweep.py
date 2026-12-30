"""The retention sweep engine: batched deletes and the ledger.

Split from :mod:`frostline.retention` (policies and preview) at the
size seam; ``retention.sweep`` re-exports :func:`sweep` here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import StateError
from frostline.retention import (
    _TARGETS,
    MAX_BATCH_SIZE,
    MAX_BATCHES,
    _canonical_ts,
    _clean_target,
    _counts,
    _cutoff,
    _policy_row,
    _Target,
)
from frostline.retention_schema import require_retention_schema
from frostline.timeutil import moment_or_now
from frostline.validation import actor_name, optional_text, require_int_range

__all__ = ["sweep"]


def _delete_batch(conn: sqlite3.Connection, spec: _Target, cutoff: str, batch_size: int) -> int:
    guard = f" AND {spec.guard}" if spec.guard else ""
    with transaction(conn):
        cursor = conn.execute(
            f"DELETE FROM {spec.table} WHERE id IN ("  # noqa: S608
            f"SELECT t.id FROM {spec.table} t {spec.join} "
            f"WHERE {_canonical_ts(spec.ts_column)} "
            f"AND t.{spec.ts_column} < ?{guard} ORDER BY t.id LIMIT ?)",
            (cutoff, batch_size),
        )
    return int(cursor.rowcount)


def _sweep_target(
    conn: sqlite3.Connection,
    spec: _Target,
    row: sqlite3.Row,
    *,
    moment: str,
    batch_size: int,
    max_batches: int,
    note: str,
    actor: str | None,
) -> dict[str, Any]:
    days = int(row["retain_days"])
    cutoff = _cutoff(moment, days)
    entry: dict[str, Any] = {
        "target": spec.name,
        "retain_days": days,
        "cutoff_at": cutoff,
        "rows_deleted": 0,
        "batches": 0,
        "truncated": False,
        "sweep_id": None,
    }
    if str(row["status"]) == "paused":
        return {**entry, "status": "skipped", "reason": "paused"}
    counts = _counts(conn, spec, cutoff)
    if not counts["present"]:
        return {**entry, "status": "skipped", "reason": "table_missing"}
    if not spec.deletable:
        return {
            **entry,
            "status": "skipped",
            "reason": "archive_only",
            "eligible_rows": counts["eligible_rows"],
        }
    deleted = 0
    batches = 0
    stop_reason = ""
    while batches < max_batches:
        # Re-judge the live policy before every batch: each batch
        # commits on its own, so an operator can pause the policy or
        # lengthen its horizon mid-sweep, and the stale plan must
        # not keep deleting rows the current policy protects.
        current = _policy_row(conn, spec.name)
        if current is None or str(current["status"]) != "active":
            stop_reason = "paused"
            break
        if int(current["retain_days"]) != days:
            stop_reason = "policy_changed"
            break
        removed = _delete_batch(conn, spec, cutoff, batch_size)
        if removed == 0:
            break
        deleted += removed
        batches += 1
        if removed < batch_size:
            break
    else:
        # The cap stopped the loop; it only truncated the sweep if
        # eligible rows actually remain (an exact-cap finish did not).
        entry["truncated"] = bool(_counts(conn, spec, cutoff)["eligible_rows"])
    if stop_reason:
        if batches == 0:
            return {**entry, "status": "skipped", "reason": stop_reason}
        entry["truncated"] = True
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO retention_sweeps "
            "(target, cutoff_at, retain_days, rows_deleted, batches, note, "
            "swept_at, swept_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (spec.name, cutoff, days, deleted, batches, note, moment, actor_name(actor)),
        )
        sweep_id = int(cursor.lastrowid or 0)
        detail = {
            "cutoff_at": cutoff,
            "retain_days": days,
            "rows_deleted": deleted,
            "batches": batches,
            "truncated": entry["truncated"],
        }
        audit.record(conn, actor, "retention.sweep", "retention_policy", spec.name, detail)
    return {
        **entry,
        "status": "swept",
        "reason": stop_reason,
        "rows_deleted": deleted,
        "batches": batches,
        "sweep_id": sweep_id,
    }


def sweep(
    conn: sqlite3.Connection,
    *,
    target: str | None = None,
    batch_size: int = 1000,
    max_batches: int = MAX_BATCHES,
    note: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Delete rows past each active policy's horizon, in batches.

    Naming an unconfigured target is an operator error, not a
    silent no-op; paused/archive-only targets report as skipped.
    ``at`` may not be in the future."""
    require_retention_schema(conn)
    batch = require_int_range(batch_size, field="batch_size", minimum=1, maximum=MAX_BATCH_SIZE)
    cap = require_int_range(max_batches, field="max_batches", minimum=1, maximum=MAX_BATCHES)
    cleaned_note = optional_text(note, field="note")
    moment = moment_or_now(at, field="at")
    if target is not None:
        spec = _clean_target(target)
        row = _policy_row(conn, spec.name)
        if row is None:
            raise StateError(f"no retention policy is configured for {spec.name}")
        planned = [(spec, row)]
    else:
        planned = [
            (spec, row)
            for spec in _TARGETS
            if (row := _policy_row(conn, spec.name)) is not None and str(row["status"]) == "active"
        ]
    entries = [
        _sweep_target(
            conn,
            spec,
            row,
            moment=moment,
            batch_size=batch,
            max_batches=cap,
            note=cleaned_note,
            actor=actor,
        )
        for spec, row in planned
    ]
    total = sum(int(entry["rows_deleted"]) for entry in entries)
    return {"at": moment, "dry_run": False, "targets": entries, "total_deleted": total}
