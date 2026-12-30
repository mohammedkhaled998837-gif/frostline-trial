"""Worker roster updates: detail edits and status changes.

Split from :mod:`frostline.labour` at the roster-update seam; the
public names are re-exported there so callers have one import point.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline import db as db_module
from frostline.errors import StateError, ValidationError
from frostline.labour import (
    MAX_HOURLY_RATE_CENTS,
    WORKER_STATUSES,
    require_worker,
    worker_record,
)
from frostline.labour_schema import require_labour_schema
from frostline.timeutil import now_ts
from frostline.validation import (
    optional_text,
    require_choice,
    require_int_range,
    require_text,
)

_audit_worker = audit.entity_recorder("worker", "labour.worker")


def update_worker(
    conn: sqlite3.Connection,
    code: str,
    *,
    name: str | None = None,
    role: str | None = None,
    hourly_rate_cents: int | None = None,
    note: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Update roster details; existing shifts keep their rate snapshot."""
    require_labour_schema(conn)
    updates: dict[str, object] = {}
    if name is not None:
        updates["name"] = require_text(name, field="worker name")
    if role is not None:
        updates["role"] = optional_text(role, field="role", max_length=80)
    if hourly_rate_cents is not None:
        updates["hourly_rate_cents"] = require_int_range(
            hourly_rate_cents,
            field="hourly rate",
            minimum=0,
            maximum=MAX_HOURLY_RATE_CENTS,
        )
    if note is not None:
        updates["note"] = optional_text(note, field="note")
    if not updates:
        raise ValidationError("nothing to update: pass at least one field")
    with db_module.transaction(conn):
        row = require_worker(conn, code)
        assignments = ", ".join(f"{column} = ?" for column in updates)
        conn.execute(
            f"UPDATE labour_workers SET {assignments} WHERE id = ?",  # noqa: S608
            [*updates.values(), int(row["id"])],
        )
        _audit_worker(
            conn, actor, "update", int(row["id"]), {"code": row["code"], "fields": sorted(updates)}
        )
        return worker_record(require_worker(conn, str(row["code"])))


def set_worker_status(
    conn: sqlite3.Connection,
    code: str,
    status: str,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Suspend, reactivate, or mark a worker as departed.

    ``left`` is terminal for rostering: the worker keeps their shift
    and task history, but cannot be given new shifts or tasks, and
    cannot be reactivated under the same code (a returning worker is
    a new roster entry, so history stays honest).
    """
    require_labour_schema(conn)
    clean_status = require_choice(status, WORKER_STATUSES, field="status")
    with db_module.transaction(conn):
        row = require_worker(conn, code)
        if row["status"] == "left" and clean_status != "left":
            raise StateError(
                f"worker {row['code']} has left and cannot be reactivated; "
                "register a new worker code instead"
            )
        if row["status"] == clean_status:
            return worker_record(row)
        conn.execute(
            "UPDATE labour_workers SET status = ?, status_changed_at = ? WHERE id = ?",
            (clean_status, now_ts(), int(row["id"])),
        )
        _audit_worker(
            conn,
            actor,
            "status",
            int(row["id"]),
            {"code": row["code"], "from": row["status"], "to": clean_status},
        )
        return worker_record(require_worker(conn, str(row["code"])))
