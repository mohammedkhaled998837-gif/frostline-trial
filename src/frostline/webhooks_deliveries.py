"""Webhook outbox: enqueue events, dispatch due deliveries, log attempts.

Splitting enqueue from dispatch means a slow or dead receiver never
blocks the warehouse operation that produced the event, and a retry
sends byte-for-byte the payload the first attempt did. A 2xx answer
is delivered; anything else retries on the fixed backoff in
``webhooks_common`` and the delivery is ``failed`` after the sixth
attempt, from where an operator can requeue it. Paused
subscriptions keep their queued deliveries but are skipped by
dispatch until resumed; a test ping is the one exception, being an
explicit operator action.

Sends happen outside any transaction; each outcome is recorded in
its own transaction afterwards, so a crash mid-batch loses at most
the in-flight attempt's bookkeeping, never the queue. The HTTP
sender is injectable so tests never touch the network; the default
sender refuses redirects, so a signed payload only ever reaches
the configured URL.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_all, transaction
from frostline.errors import StateError, ValidationError
from frostline.timeutil import now_ts
from frostline.validation import require_choice, require_pagination, where_clause
from frostline.webhooks_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DELIVERY_SELECT,
    DELIVERY_STATUSES,
    Sender,
    build_ping_payload,
    clean_timeout,
    delivery_row,
    insert_delivery,
    payload_bytes,
    present_delivery,
    present_subscription,
    sign_with_digest,
    subscription_row,
)
from frostline.webhooks_enqueue import enqueue_event, enqueue_from_audit
from frostline.webhooks_schema import require_webhooks_schema
from frostline.webhooks_stats import delivery_stats

__all__ = [
    "delivery_attempts",
    "delivery_stats",
    "dispatch_due",
    "enqueue_event",
    "enqueue_from_audit",
    "get_delivery",
    "list_deliveries",
    "preview_ping",
    "requeue_delivery",
    "send_test_ping",
]

_audit_delivery = audit.entity_recorder("webhook_delivery", "webhook")
_audit_subscription = audit.entity_recorder("webhook_subscription", "webhook")


def get_delivery(conn: sqlite3.Connection, delivery_id: int) -> dict[str, Any]:
    """One delivery with its stored payload."""
    require_webhooks_schema(conn)
    return present_delivery(delivery_row(conn, delivery_id))


def list_deliveries(
    conn: sqlite3.Connection,
    *,
    subscription_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Deliveries newest first, optionally filtered."""
    require_webhooks_schema(conn)
    require_pagination(limit, offset)
    clauses: list[str] = []
    params: list[object] = []
    if subscription_id is not None:
        if isinstance(subscription_id, bool) or not isinstance(subscription_id, int):
            raise ValidationError(
                f"subscription id must be a whole number, got {subscription_id!r}"
            )
        clauses.append("d.subscription_id = ?")
        params.append(subscription_id)
    if status is not None:
        clauses.append("d.status = ?")
        params.append(require_choice(status, DELIVERY_STATUSES, field="status"))
    rows = fetch_all(
        conn,
        f"{DELIVERY_SELECT} {where_clause(clauses)} ORDER BY d.id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return [present_delivery(row) for row in rows]


def delivery_attempts(conn: sqlite3.Connection, delivery_id: int) -> list[dict[str, Any]]:
    """Every recorded attempt for one delivery, in order."""
    require_webhooks_schema(conn)
    delivery_row(conn, delivery_id)
    rows = fetch_all(
        conn,
        "SELECT * FROM webhook_delivery_attempts WHERE delivery_id = ? ORDER BY attempt_no",
        (delivery_id,),
    )
    return [
        {
            "id": int(row["id"]),
            "delivery_id": int(row["delivery_id"]),
            "attempt_no": int(row["attempt_no"]),
            "outcome": str(row["outcome"]),
            "status_code": row["status_code"],
            "error": str(row["error"]),
            "attempted_at": str(row["attempted_at"]),
        }
        for row in rows
    ]


def requeue_delivery(
    conn: sqlite3.Connection, delivery_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Give a failed delivery a fresh attempt budget, due now.

    Attempt history is kept; numbering continues where it left off
    while the budget counter restarts.
    """
    require_webhooks_schema(conn)
    with transaction(conn):
        row = delivery_row(conn, delivery_id)
        if str(row["status"]) != "failed":
            raise StateError(
                f"delivery {delivery_id} is {row['status']}; only failed deliveries requeue"
            )
        conn.execute(
            "UPDATE webhook_deliveries SET status = 'pending', attempt_count = 0, "
            "next_attempt_at = '', last_error = '' WHERE id = ? AND status = 'failed'",
            (delivery_id,),
        )
        _audit_delivery(
            conn,
            actor,
            "delivery_requeued",
            delivery_id,
            {"subscription_id": int(row["subscription_id"]), "event_type": str(row["event_type"])},
        )
        row = delivery_row(conn, delivery_id)
    return present_delivery(row)


def preview_ping(conn: sqlite3.Connection, subscription_id: int) -> dict[str, Any]:
    """Ping payload, body, and signature without sending anything."""
    require_webhooks_schema(conn)
    row = subscription_row(conn, subscription_id)
    payload = build_ping_payload(present_subscription(row))
    body = payload_bytes(payload)
    return {
        "subscription_id": subscription_id,
        "url": str(row["url"]),
        "payload": payload,
        "body": body.decode("utf-8"),
        "signature": sign_with_digest(str(row["secret_hash"]), body),
    }


def send_test_ping(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    sender: Sender | None = None,
    actor: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Queue and immediately attempt a ping, even while paused."""
    require_webhooks_schema(conn)
    timeout = clean_timeout(timeout)
    created = now_ts()
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        payload = build_ping_payload(present_subscription(row), occurred_at=created)
        delivery_id = insert_delivery(conn, subscription_id, payload, created)
        _audit_subscription(
            conn,
            actor,
            "ping_sent",
            subscription_id,
            {"name": str(row["name"]), "delivery_id": delivery_id},
        )
    result = _attempt_delivery(
        conn, delivery_id, sender=sender or _urllib_sender, at=created, timeout=timeout
    )
    delivery = get_delivery(conn, delivery_id)
    delivery["outcome"] = result["outcome"]
    return delivery


# Dispatch lives in ``webhooks_dispatch`` (split for size);
# re-exported here so callers see one deliveries module.
from frostline.webhooks_dispatch import (  # noqa: E402
    _attempt_delivery,
    _urllib_sender,
    dispatch_due,
)
