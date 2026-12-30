"""Webhook delivery dispatch: claim due rows, send, record outcomes.

Split from ``webhooks_deliveries`` at the dispatch seam; that module
re-exports :func:`dispatch_due` so callers keep one import. Sends
happen outside any transaction; each outcome is recorded in its own
transaction afterwards, so a crash mid-batch loses at most the
in-flight attempt's bookkeeping, never the queue. The HTTP sender is
injectable so tests never touch the network; the default sender
refuses redirects, so a signed payload only ever reaches the
configured URL.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

import frostline
from frostline.db import fetch_all, fetch_one, transaction
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import capped_limit
from frostline.webhooks_common import (
    DEFAULT_TIMEOUT_SECONDS,
    Sender,
    clean_moment,
    clean_timeout,
    delivery_row,
    retry_delay_seconds,
    sign_with_digest,
)
from frostline.webhooks_schema import require_webhooks_schema

__all__ = ["dispatch_due"]


def _attempt_delivery(
    conn: sqlite3.Connection,
    delivery_id: int,
    *,
    sender: Sender,
    at: str,
    timeout: float,
    require_active: bool = False,
) -> dict[str, Any]:
    timeout = clean_timeout(timeout)
    claimed = _claim_delivery(
        conn, delivery_id, at=at, timeout=timeout, require_active=require_active
    )
    if isinstance(claimed, dict):
        return claimed
    row, attempt_count = claimed
    body = str(row["payload"]).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"Frostline/{frostline.__version__}",
        "X-Frostline-Event": str(row["event_type"]),
        "X-Frostline-Delivery": str(delivery_id),
        "X-Frostline-Signature": sign_with_digest(str(row["secret_hash"]), body),
    }
    status_code: int | None = None
    error = ""
    try:
        answered = sender(str(row["url"]), body, headers, timeout)
        if isinstance(answered, bool) or not isinstance(answered, int):
            error = f"sender returned a non-integer status: {answered!r}"
        else:
            status_code = answered
    except Exception as exc:  # transport failure is a delivery outcome
        error = _scrub_error(f"{type(exc).__name__}: {exc}", str(row["secret_hash"]))
    delivered = status_code is not None and 200 <= status_code < 300
    if not delivered and not error:
        error = f"receiver answered HTTP {status_code}"
    with transaction(conn):
        current = delivery_row(conn, delivery_id)
        if str(current["status"]) != "pending":
            return {
                "delivery_id": delivery_id,
                "outcome": "skipped",
                "status": str(current["status"]),
            }
        next_no = fetch_one(
            conn,
            "SELECT COALESCE(MAX(attempt_no), 0) + 1 AS n FROM webhook_delivery_attempts "
            "WHERE delivery_id = ?",
            (delivery_id,),
        )
        conn.execute(
            "INSERT INTO webhook_delivery_attempts (delivery_id, attempt_no, outcome, "
            "status_code, error, attempted_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                delivery_id,
                int(next_no["n"]) if next_no else attempt_count,
                "delivered" if delivered else "failed",
                status_code,
                "" if delivered else error,
                at,
            ),
        )
        delay = None if delivered else retry_delay_seconds(attempt_count)
        if delivered:
            status, next_at, delivered_at = "delivered", "", at
        elif delay is None:
            status, next_at, delivered_at = "failed", "", ""
        else:
            status = "pending"
            next_at = format_ts(parse_ts(at) + timedelta(seconds=delay))
            delivered_at = ""
        conn.execute(
            "UPDATE webhook_deliveries SET status = ?, attempt_count = ?, "
            "next_attempt_at = ?, last_attempt_at = ?, last_status_code = ?, "
            "last_error = ?, delivered_at = ? WHERE id = ? AND status = 'pending' "
            "AND attempt_count = ?",
            (
                status,
                attempt_count,
                next_at,
                at,
                status_code,
                "" if delivered else error,
                delivered_at,
                delivery_id,
                attempt_count,
            ),
        )
    return {
        "delivery_id": delivery_id,
        "outcome": "delivered" if delivered else "failed",
        "status": status,
        "status_code": status_code,
        "error": "" if delivered else error,
        "attempt_count": attempt_count,
        "next_attempt_at": next_at,
    }


def dispatch_due(
    conn: sqlite3.Connection,
    *,
    sender: Sender | None = None,
    now: str | None = None,
    limit: int = 50,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Attempt every due pending delivery for active subscriptions."""
    require_webhooks_schema(conn)
    capped_limit(limit)
    timeout = clean_timeout(timeout)
    moment = clean_moment(now)
    rows = fetch_all(
        conn,
        "SELECT d.id AS id FROM webhook_deliveries d "
        "JOIN webhook_subscriptions s ON s.id = d.subscription_id "
        "WHERE d.status = 'pending' AND s.status = 'active' "
        "AND (d.next_attempt_at = '' OR d.next_attempt_at <= ?) "
        "ORDER BY d.id LIMIT ?",
        (moment, limit),
    )
    send = sender or _urllib_sender
    results = [
        _attempt_delivery(
            conn, int(row["id"]), sender=send, at=moment, timeout=timeout, require_active=True
        )
        for row in rows
    ]
    return {
        "attempted": len(results),
        "delivered": sum(1 for r in results if r["outcome"] == "delivered"),
        "retried": sum(1 for r in results if r["status"] == "pending"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "results": results,
    }


# Claiming a delivery lives in ``webhooks_claim`` and the default
# sender and error scrubbing in ``webhooks_sender``; re-exported
# here so callers keep one dispatch surface.
from frostline.webhooks_claim import _claim_delivery  # noqa: E402
from frostline.webhooks_sender import _MAX_ERROR_CHARS as _MAX_ERROR_CHARS  # noqa: E402, PLC0414
from frostline.webhooks_sender import _SIGNATURE_RE as _SIGNATURE_RE  # noqa: E402, PLC0414
from frostline.webhooks_sender import _NoRedirect as _NoRedirect  # noqa: E402, PLC0414
from frostline.webhooks_sender import _scrub_error as _scrub_error  # noqa: E402, PLC0414
from frostline.webhooks_sender import _urllib_sender as _urllib_sender  # noqa: E402, PLC0414
