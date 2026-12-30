"""Append-only audit trail for operational changes.

Every service that changes state records who did what to which record.
The audit log is never updated or deleted by application code; it is
the answer to "who moved that pallet, and when" months later.
``entry_dict`` is the one place a stored row becomes the dict every
reader presents, so detail decoding cannot drift between them.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Any, Protocol

from frostline.observability_logging import _redact
from frostline.timeutil import now_ts
from frostline.validation import actor_name, where_clause


def record(  # noqa: PLR0917 - the domain _audit wrappers mirror this shape
    conn: sqlite3.Connection,
    actor: str | None,
    action: str,
    entity: str,
    entity_id: object = "",
    detail: dict[str, Any] | str = "",
) -> int:
    """Append one audit entry inside the caller's transaction.

    Positional like the domain ``_audit`` wrappers, so a call site
    reads ``audit.record(conn, actor, "lot.move", "lot", code, {...})``
    in one or two lines instead of a six-line keyword block repeated
    at every mutation; keyword callers keep working unchanged.
    """
    if isinstance(detail, dict):
        detail_text = json.dumps(detail, sort_keys=True, separators=(",", ":"))
    else:
        detail_text = detail
    cursor = conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (actor_name(actor), action, entity, str(entity_id), detail_text, now_ts()),
    )
    return int(cursor.lastrowid or 0)


class EntityRecorder(Protocol):
    """Audit recorder with the entity and action prefix already fixed."""

    def __call__(
        self,
        conn: sqlite3.Connection,
        actor: str | None,
        action: str,
        entity_id: object = "",
        detail: dict[str, Any] | str = "",
    ) -> None: ...


def entity_recorder(entity: str, action_prefix: str) -> EntityRecorder:
    """Build a domain ``_audit`` recorder for one entity kind.

    A service that only ever audits one entity would otherwise spell
    the entity and the full dotted action at every mutation, or hand
    write the same forwarding wrapper each domain already has. The
    recorder fixes both once, so a call site reads
    ``_audit(conn, actor, "create", code, {...})`` and still lands the
    exact ``<prefix>.create`` action on ``entity`` in the trail.
    """

    def record_entity(
        conn: sqlite3.Connection,
        actor: str | None,
        action: str,
        entity_id: object = "",
        detail: dict[str, Any] | str = "",
    ) -> None:
        record(conn, actor, f"{action_prefix}.{action}", entity, entity_id, detail)

    return record_entity


def recent(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
    entity: str | None = None,
    entity_id: object | None = None,
) -> list[sqlite3.Row]:
    """Most recent audit entries first, optionally filtered to a record."""
    clauses: list[str] = []
    params: list[object] = []
    if entity is not None:
        clauses.append("entity = ?")
        params.append(entity)
    if entity_id is not None:
        clauses.append("entity_id = ?")
        params.append(str(entity_id))
    where = where_clause(clauses)
    params.append(limit)
    return list(
        conn.execute(
            f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ?",  # noqa: S608
            params,
        )
    )


def entry_dict(
    row: sqlite3.Row,
    *,
    redact: bool = True,
    decode_list_detail: bool = True,
) -> dict[str, Any]:
    """One audit row as a presentation dict, detail decoded.

    A JSON-object detail (or JSON-list, when ``decode_list_detail``)
    comes back decoded; anything else, broken JSON included, stays
    the stored string. With ``redact``, secret-looking keys are
    masked with the logging layer's rules. The interchange feed
    opts out of both, forwarding detail exactly as stored.
    """
    detail: Any = str(row["detail"])
    prefixes = ("{", "[") if decode_list_detail else ("{",)
    if detail.startswith(prefixes):
        with contextlib.suppress(json.JSONDecodeError):
            detail = json.loads(detail)
    if redact and isinstance(detail, dict):
        detail = _redact(detail)
    elif redact and isinstance(detail, list):
        # A top-level list payload must not smuggle secret keys past
        # the dict-only redaction path.
        detail = [_redact(item) if isinstance(item, dict) else item for item in detail]
    return {
        "id": int(row["id"]),
        "actor": str(row["actor"]),
        "action": str(row["action"]),
        "entity": str(row["entity"]),
        "entity_id": str(row["entity_id"]),
        "detail": detail,
        "created_at": str(row["created_at"]),
    }
