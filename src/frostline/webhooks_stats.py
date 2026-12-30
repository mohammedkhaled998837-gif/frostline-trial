"""Webhook delivery statistics, split from ``webhooks_deliveries``."""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.db import fetch_all, fetch_one
from frostline.webhooks_common import (
    DELIVERY_STATUSES,
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    SUBSCRIPTION_STATUSES,
    clean_moment,
)
from frostline.webhooks_schema import require_webhooks_schema

__all__ = ["delivery_stats"]


def delivery_stats(conn: sqlite3.Connection, *, now: str | None = None) -> dict[str, Any]:
    """Subscription/delivery counts and how much work is due."""
    require_webhooks_schema(conn)
    moment = clean_moment(now)
    subscriptions = {
        str(row["status"]): int(row["n"])
        for row in fetch_all(
            conn, "SELECT status, COUNT(*) AS n FROM webhook_subscriptions GROUP BY status"
        )
    }
    deliveries = {
        str(row["status"]): int(row["n"])
        for row in fetch_all(
            conn, "SELECT status, COUNT(*) AS n FROM webhook_deliveries GROUP BY status"
        )
    }
    due = fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM webhook_deliveries d "
        "JOIN webhook_subscriptions s ON s.id = d.subscription_id "
        "WHERE d.status = 'pending' AND s.status = 'active' "
        "AND (d.next_attempt_at = '' OR d.next_attempt_at <= ?)",
        (moment,),
    )
    return {
        "subscriptions": {s: subscriptions.get(s, 0) for s in SUBSCRIPTION_STATUSES},
        "deliveries": {s: deliveries.get(s, 0) for s in DELIVERY_STATUSES},
        "due_now": int(due["n"]) if due else 0,
        "max_attempts": MAX_ATTEMPTS,
        "retry_delays_seconds": list(RETRY_DELAYS_SECONDS),
    }
