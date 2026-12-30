"""Webhook subscriptions: registration, pausing, and secret rotation.

Split from ``webhooks``: that module re-exports the subscription
names defined here alongside the delivery engine in
``webhooks_deliveries`` and the validation, payload, and signing
helpers, so callers keep one import. The
signing secret is shown exactly once, at creation or rotation, and
only its SHA-256 hash is stored. Pausing is a status flip, never a
delete: queued deliveries stay queued and the delivery log keeps
pointing at a real subscription.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline import audit
from frostline.db import fetch_one, transaction
from frostline.errors import ConflictError
from frostline.timeutil import now_ts
from frostline.validation import (
    actor_name,
    require_pagination,
    require_text,
)
from frostline.validation_query import presented_choice_page
from frostline.webhooks_schema import require_webhooks_schema
from frostline.webhooks_validation import (
    SUBSCRIPTION_STATUSES,
    clean_prefixes,
    clean_secret,
    clean_url,
    hash_secret,
    present_subscription,
    subscription_row,
)

_audit = audit.entity_recorder("webhook_subscription", "webhook")

__all__ = [
    "create_subscription",
    "get_subscription",
    "list_subscriptions",
    "pause_subscription",
    "resume_subscription",
    "rotate_secret",
]


def create_subscription(
    conn: sqlite3.Connection,
    *,
    name: str,
    url: str,
    event_prefixes: tuple[str, ...] | list[str],
    secret: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Register a subscription; the secret is shown once, here."""
    require_webhooks_schema(conn)
    cleaned_name = require_text(name, field="name", max_length=120)
    cleaned_url = clean_url(url)
    cleaned_prefixes = clean_prefixes(event_prefixes)
    plaintext = clean_secret(secret)
    digest = hash_secret(plaintext)
    created = now_ts()
    with transaction(conn):
        clash = fetch_one(
            conn,
            "SELECT id FROM webhook_subscriptions WHERE name = ? COLLATE NOCASE",
            (cleaned_name,),
        )
        if clash is not None:
            raise ConflictError(f"a webhook subscription named {cleaned_name!r} already exists")
        prefixes = ",".join(cleaned_prefixes)
        by = actor_name(actor)
        cursor = conn.execute(
            "INSERT INTO webhook_subscriptions (name, url, secret_prefix, secret_hash, "
            "event_prefixes, created_at, created_by, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cleaned_name, cleaned_url, digest[:12], digest, prefixes, created, by, created, by),
        )
        subscription_id = int(cursor.lastrowid or 0)
        payload = {
            "name": cleaned_name,
            "url": cleaned_url,
            "event_prefixes": list(cleaned_prefixes),
        }
        _audit(conn, actor, "created", subscription_id, payload)
        row = subscription_row(conn, subscription_id)
    result = present_subscription(row)
    result["secret"] = plaintext
    return result


def get_subscription(conn: sqlite3.Connection, subscription_id: int) -> dict[str, Any]:
    """One subscription's metadata (never the secret or its hash)."""
    require_webhooks_schema(conn)
    return present_subscription(subscription_row(conn, subscription_id))


def list_subscriptions(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Subscriptions by name, optionally filtered by status."""
    require_webhooks_schema(conn)
    require_pagination(limit, offset)
    return presented_choice_page(
        conn,
        "SELECT * FROM webhook_subscriptions",
        (("status", status, SUBSCRIPTION_STATUSES, "status"),),
        order_by="name COLLATE NOCASE",
        limit=limit,
        offset=offset,
        present=present_subscription,
    )


def _set_status(
    conn: sqlite3.Connection, subscription_id: int, status: str, actor: str | None
) -> dict[str, Any]:
    require_webhooks_schema(conn)
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        if str(row["status"]) != status:
            conn.execute(
                "UPDATE webhook_subscriptions SET status = ?, updated_at = ?, "
                "updated_by = ? WHERE id = ? AND status <> ?",
                (status, now_ts(), actor_name(actor), subscription_id, status),
            )
            _audit(
                conn,
                actor,
                "paused" if status == "paused" else "resumed",
                subscription_id,
                {"name": str(row["name"])},
            )
            row = subscription_row(conn, subscription_id)
    return present_subscription(row)


def pause_subscription(
    conn: sqlite3.Connection, subscription_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Pause dispatch; queued deliveries wait. Idempotent."""
    return _set_status(conn, subscription_id, "paused", actor)


def resume_subscription(
    conn: sqlite3.Connection, subscription_id: int, *, actor: str | None = None
) -> dict[str, Any]:
    """Resume dispatch of queued deliveries. Idempotent."""
    return _set_status(conn, subscription_id, "active", actor)


def rotate_secret(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    secret: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Replace the signing secret; the new one is shown once, here.

    Deliveries already queued are signed with the new secret when
    they are dispatched, so receivers should accept the new secret
    before rotation, not after.
    """
    require_webhooks_schema(conn)
    plaintext = clean_secret(secret)
    digest = hash_secret(plaintext)
    with transaction(conn):
        row = subscription_row(conn, subscription_id)
        conn.execute(
            "UPDATE webhook_subscriptions SET secret_prefix = ?, secret_hash = ?, "
            "updated_at = ?, updated_by = ? WHERE id = ?",
            (digest[:12], digest, now_ts(), actor_name(actor), subscription_id),
        )
        _audit(conn, actor, "secret_rotated", subscription_id, {"name": str(row["name"])})
        row = subscription_row(conn, subscription_id)
    result = present_subscription(row)
    result["secret"] = plaintext
    return result
