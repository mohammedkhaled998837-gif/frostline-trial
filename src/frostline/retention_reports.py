"""Read-only retention reporting: policy listing, preview, ledger.

Split from :mod:`frostline.retention` (policy writes) at the size
seam; ``retention`` re-exports these names so callers keep one
module to import.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all
from frostline.errors import StateError
from frostline.retention import (
    _TARGETS,
    _clean_days,
    _clean_target,
    _counts,
    _cutoff,
    _policy_row,
    _present,
)
from frostline.retention_schema import require_retention_schema
from frostline.timeutil import clean_ts, now_ts
from frostline.validation import require_pagination

__all__ = ["list_policies", "list_sweeps", "preview"]


def _moment(value: str | None) -> str:
    return now_ts() if value is None else clean_ts(value, field="at")


def list_policies(conn: sqlite3.Connection, *, at: str | None = None) -> list[dict[str, Any]]:
    """Every allowlisted target with policy and counts, configured or not."""
    require_retention_schema(conn)
    moment = _moment(at)
    listed: list[dict[str, Any]] = []
    for spec in _TARGETS:
        row = _policy_row(conn, spec.name)
        presented = _present(spec, row)
        if row is None:
            counts = _counts(conn, spec, moment)
            counts["eligible_rows"] = None
            presented.update(counts, cutoff_at=None)
        else:
            cutoff = _cutoff(moment, int(row["retain_days"]))
            presented.update(_counts(conn, spec, cutoff), cutoff_at=cutoff)
        listed.append(presented)
    return listed


def preview(
    conn: sqlite3.Connection,
    *,
    target: str | None = None,
    retain_days: int | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """Dry run per target; ``retain_days`` sizes an unconfigured horizon.

    ``at`` may be future here: previewing deletes nothing."""
    require_retention_schema(conn)
    moment = _moment(at)
    if target is not None:
        spec = _clean_target(target)
        row = _policy_row(conn, spec.name)
        if retain_days is None and row is None:
            raise StateError(
                f"no retention policy is configured for {spec.name}; "
                "pass retain_days to preview a horizon"
            )
        if retain_days is not None:
            days = _clean_days(retain_days)
        elif row is None:  # guarded above; fail closed regardless
            raise StateError(
                f"no retention policy is configured for {spec.name}; "
                "pass retain_days to preview a horizon"
            )
        else:
            days = int(row["retain_days"])
        planned = [(spec, row, days)]
    else:
        if retain_days is not None:
            raise StateError("retain_days preview needs a single target")
        planned = [
            (spec, row, int(row["retain_days"]))
            for spec in _TARGETS
            if (row := _policy_row(conn, spec.name)) is not None
        ]
    entries: list[dict[str, Any]] = []
    total_deletable = 0
    for spec, row, days in planned:
        cutoff = _cutoff(moment, days)
        counts = _counts(conn, spec, cutoff)
        status = str(row["status"]) if row is not None else None
        if not counts["present"]:
            action = "table_missing"
        elif not spec.deletable:
            action = "archive_only"
        elif status == "paused":
            action = "paused"
        else:
            action = "delete"
            total_deletable += int(counts["eligible_rows"] or 0)
        entry = {
            "target": spec.name,
            "status": status,
            "retain_days": days,
            "cutoff_at": cutoff,
            "deletable": spec.deletable,
            "action": action,
        }
        entries.append({**entry, **counts})
    return {
        "at": moment,
        "dry_run": True,
        "targets": entries,
        "total_eligible_deletable": total_deletable,
    }


def list_sweeps(
    conn: sqlite3.Connection,
    *,
    target: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """The sweep ledger, newest first."""
    require_retention_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if target is not None:
        clauses.append("target = ?")
        params.append(_clean_target(target).name)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = fetch_all(
        conn,
        f"SELECT * FROM retention_sweeps {where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
        (*params, limit, offset),
    )
    return [
        {
            "id": int(row["id"]),
            "target": str(row["target"]),
            "cutoff_at": str(row["cutoff_at"]),
            "retain_days": int(row["retain_days"]),
            "rows_deleted": int(row["rows_deleted"]),
            "batches": int(row["batches"]),
            "note": str(row["note"]),
            "swept_at": str(row["swept_at"]),
            "swept_by": str(row["swept_by"]),
        }
        for row in rows
    ]
