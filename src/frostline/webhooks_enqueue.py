"""Webhook outbox enqueueing, split from ``webhooks_deliveries``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from frostline.db import fetch_all, fetch_one, transaction
from frostline.errors import NotFoundError, ValidationError
from frostline.timeutil import now_ts
from frostline.webhooks_common import (
    build_payload,
    delivery_row,
    insert_delivery,
    matches_event,
    present_delivery,
)
from frostline.webhooks_schema import require_webhooks_schema

__all__ = ["enqueue_event", "enqueue_from_audit"]


def enqueue_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    entity: str = "",
    entity_id: object = "",
    detail: Mapping[str, Any] | None = None,
    actor: str = "",
    occurred_at: str | None = None,
) -> list[dict[str, Any]]:
    """Queue one delivery per active subscription matching the event.

    Paused subscriptions are skipped entirely (the event is not
    held for them); subscriptions created later never see events
    from before they existed.
    """
    require_webhooks_schema(conn)
    payload = build_payload(
        event_type,
        entity=entity,
        entity_id=entity_id,
        detail=detail,
        actor=actor,
        occurred_at=occurred_at,
    )
    created = now_ts()
    deliveries: list[dict[str, Any]] = []
    with transaction(conn):
        rows = fetch_all(
            conn, "SELECT * FROM webhook_subscriptions WHERE status = 'active' ORDER BY id"
        )
        for row in rows:
            prefixes = str(row["event_prefixes"]).split(",")
            if matches_event(prefixes, str(payload["type"])):
                delivery_id = insert_delivery(conn, int(row["id"]), payload, created)
                deliveries.append(present_delivery(delivery_row(conn, delivery_id)))
    return deliveries


def enqueue_from_audit(conn: sqlite3.Connection, audit_id: int) -> list[dict[str, Any]]:
    """Queue deliveries for one existing audit-log entry."""
    require_webhooks_schema(conn)
    if isinstance(audit_id, bool) or not isinstance(audit_id, int):
        raise ValidationError(f"audit id must be a whole number, got {audit_id!r}")
    row = fetch_one(conn, "SELECT * FROM audit_log WHERE id = ?", (audit_id,))
    if row is None:
        raise NotFoundError("audit entry", audit_id)
    try:
        parsed = json.loads(str(row["detail"]))
    except (ValueError, TypeError):
        parsed = {"detail": str(row["detail"])}
    detail = parsed if isinstance(parsed, dict) else {"detail": parsed}
    return enqueue_event(
        conn,
        str(row["action"]),
        entity=str(row["entity"]),
        entity_id=str(row["entity_id"]),
        detail=detail,
        actor=str(row["actor"]),
        occurred_at=str(row["created_at"]),
    )
