"""Claiming one webhook delivery for sending.

Split from ``webhooks_dispatch`` at the claim seam; that module
re-exports :func:`_claim_delivery` so callers keep one import.
The claim bumps the attempt counter and leases the row past the
send window in one guarded write transaction, so two dispatchers
racing the same delivery never send it twice at once.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from frostline.db import fetch_one, transaction
from frostline.errors import NotFoundError
from frostline.timeutil import format_ts, parse_ts
from frostline.webhooks_validation import MAX_ATTEMPTS


def _claim_delivery(
    conn: sqlite3.Connection,
    delivery_id: int,
    *,
    at: str,
    timeout: float,
    require_active: bool,
) -> tuple[sqlite3.Row, int] | dict[str, Any]:
    """Claim one delivery for sending, or explain why it is skipped.

    Bump the attempt counter and lease the row past the send
    window, guarded on the values just read, in one write
    transaction. A second dispatcher racing this send either no
    longer sees the row as due or loses the claim, so the receiver
    is never sent the same delivery twice at once. A crash
    mid-send leaves the attempt counted and the row due again
    after the lease, which is the honest bookkeeping.
    """
    with transaction(conn):
        row = fetch_one(
            conn,
            "SELECT d.*, s.url AS url, s.secret_hash AS secret_hash, "
            "s.status AS subscription_status "
            "FROM webhook_deliveries d JOIN webhook_subscriptions s "
            "ON s.id = d.subscription_id WHERE d.id = ?",
            (delivery_id,),
        )
        if row is None:
            raise NotFoundError("webhook delivery", delivery_id)
        if str(row["status"]) != "pending" or (
            require_active and str(row["subscription_status"]) != "active"
        ):
            return {
                "delivery_id": delivery_id,
                "outcome": "skipped",
                "status": str(row["status"]),
            }
        if int(row["attempt_count"]) >= MAX_ATTEMPTS:
            conn.execute(
                "UPDATE webhook_deliveries SET status = 'failed', next_attempt_at = '' "
                "WHERE id = ? AND status = 'pending'",
                (delivery_id,),
            )
            return {"delivery_id": delivery_id, "outcome": "skipped", "status": "failed"}
        try:
            lease = format_ts(parse_ts(at) + timedelta(seconds=max(120.0, timeout * 4 + 60)))
        except OverflowError:
            lease = at
        claimed = conn.execute(
            "UPDATE webhook_deliveries SET attempt_count = attempt_count + 1, "
            "next_attempt_at = ? WHERE id = ? AND status = 'pending' "
            "AND attempt_count = ? AND next_attempt_at = ?",
            (lease, delivery_id, int(row["attempt_count"]), str(row["next_attempt_at"])),
        )
        if claimed.rowcount != 1:
            return {
                "delivery_id": delivery_id,
                "outcome": "skipped",
                "status": "pending",
            }
        return row, int(row["attempt_count"]) + 1
