"""Data-retention policies and sweeps for operational logs.

A policy says "keep this many days of that log"; a sweep deletes
rows strictly older than the horizon in bounded batches and
ledgers what it did. Preview is the dry run: same counts, no deletes.

The sweepable tables are a fixed allowlist, never operator input:
``portal_access_log`` rows age out by time;
``webhook_delivery_attempts`` rows age out only once their
delivery is terminal (``delivered``/``failed``), because attempts
under a pending delivery are the retry evidence; ``readings`` is
archive-counts only, since sensor readings are the cold-chain
evidence behind excursion verdicts. The audit log and every
financial table are absent from the allowlist and cannot be added
by configuration. Each delete batch commits on its own; the ledger
row and audit entry land in one transaction after a target's batches.

Policy writes live here; the target allowlist and shared helpers
live in ``retention_common`` and are re-exported below."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import transaction
from frostline.errors import NotFoundError, ValidationError
from frostline.retention_schema import require_retention_schema
from frostline.timeutil import moment_or_now
from frostline.validation import actor_name, optional_text

_audit = audit.entity_recorder("retention_policy", "retention")


__all__ = [
    "MAX_BATCHES",
    "MAX_BATCH_SIZE",
    "MAX_RETAIN_DAYS",
    "POLICY_STATUSES",
    "TARGETS",
    "get_policy",
    "list_policies",
    "list_sweeps",
    "pause_policy",
    "preview",
    "resume_policy",
    "set_policy",
    "sweep",
]


def set_policy(
    conn: sqlite3.Connection,
    *,
    target: str,
    retain_days: int,
    note: str | None = None,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Create or update a policy; updating keeps its status, new ones start active."""
    require_retention_schema(conn)
    spec = _clean_target(target)
    days = _clean_days(retain_days)
    cleaned_note = optional_text(note, field="note")
    moment = moment_or_now(at, field="at")
    who = actor_name(actor)
    with transaction(conn):
        existing = _policy_row(conn, spec.name)
        if existing is not None and moment < str(existing["updated_at"]):
            raise ValidationError(
                f"at {moment} is before the policy's last update {existing['updated_at']}"
            )
        if existing is None:
            conn.execute(
                "INSERT INTO retention_policies "
                "(target, retain_days, status, note, created_at, created_by, "
                "updated_at, updated_by) VALUES (?, ?, 'active', ?, ?, ?, ?, ?)",
                (spec.name, days, cleaned_note, moment, who, moment, who),
            )
            previous: int | None = None
        else:
            previous = int(existing["retain_days"])
            conn.execute(
                "UPDATE retention_policies SET retain_days = ?, note = ?, "
                "updated_at = ?, updated_by = ? WHERE target = ?",
                (days, cleaned_note, moment, who, spec.name),
            )
        detail = {"retain_days": days, "previous_retain_days": previous}
        _audit(conn, actor, "policy_set", spec.name, detail)
        row = _policy_row(conn, spec.name)
    return _present(spec, row)


def _set_status(
    conn: sqlite3.Connection,
    target: str,
    status: str,
    *,
    at: str | None,
    actor: str | None,
) -> dict[str, Any]:
    require_retention_schema(conn)
    spec = _clean_target(target)
    moment = moment_or_now(at, field="at")
    with transaction(conn):
        row = _policy_row(conn, spec.name)
        if row is None:
            raise NotFoundError("retention policy", spec.name)
        if moment < str(row["updated_at"]):
            raise ValidationError(
                f"at {moment} is before the policy's last update {row['updated_at']}"
            )
        if str(row["status"]) != status:
            conn.execute(
                "UPDATE retention_policies SET status = ?, updated_at = ?, "
                "updated_by = ? WHERE target = ?",
                (status, moment, actor_name(actor), spec.name),
            )
            detail = {"retain_days": int(row["retain_days"])}
            _audit(conn, actor, f"policy_{status}", spec.name, detail)
            row = _policy_row(conn, spec.name)
    return _present(spec, row)


def pause_policy(
    conn: sqlite3.Connection,
    target: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Pause a policy: sweeps skip it until resumed. Idempotent."""
    return _set_status(conn, target, "paused", at=at, actor=actor)


def resume_policy(
    conn: sqlite3.Connection,
    target: str,
    *,
    at: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Resume a paused policy. Idempotent."""
    return _set_status(conn, target, "active", at=at, actor=actor)


def get_policy(conn: sqlite3.Connection, target: str) -> dict[str, Any]:
    """One target's policy, ``configured: False`` when none is set."""
    require_retention_schema(conn)
    spec = _clean_target(target)
    return _present(spec, _policy_row(conn, spec.name))


# The target allowlist and shared helpers live in retention_common,
# reporting (list/preview/ledger) in retention_reports, and the sweep
# engine in retention_sweep (size seams); re-exported here so callers
# keep one module to import. The common import comes first because
# retention_reports / retention_sweep read its private names from
# this module at import time.
from frostline.retention_common import (  # noqa: E402
    _BY_NAME,  # noqa: F401
    MAX_BATCH_SIZE,
    MAX_BATCHES,
    MAX_RETAIN_DAYS,
    POLICY_STATUSES,
    TARGETS,
)
from frostline.retention_common import _TARGETS as _TARGETS  # noqa: E402, PLC0414
from frostline.retention_common import _canonical_ts as _canonical_ts  # noqa: E402, PLC0414
from frostline.retention_common import _clean_days as _clean_days  # noqa: E402, PLC0414
from frostline.retention_common import _clean_target as _clean_target  # noqa: E402, PLC0414
from frostline.retention_common import _counts as _counts  # noqa: E402, PLC0414
from frostline.retention_common import _cutoff as _cutoff  # noqa: E402, PLC0414
from frostline.retention_common import _policy_row as _policy_row  # noqa: E402, PLC0414
from frostline.retention_common import _present as _present  # noqa: E402, PLC0414
from frostline.retention_common import _Target as _Target  # noqa: E402, PLC0414
from frostline.retention_reports import list_policies, list_sweeps, preview  # noqa: E402
from frostline.retention_sweep import sweep  # noqa: E402
