"""Webhook delivery coherence for snapshot import (version 16).

Split out of :mod:`frostline.interchange_import_webhooks` at the
size seam. The handlers record every delivery they create or
change in a touched set on the importer; after the attempt log
imports, those deliveries are re-judged against it: attempt
numbers are contiguous, the budget counter never exceeds the
log, stamps and the retry schedule agree with the latest
attempt, and only a delivered delivery's latest attempt
succeeded.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from frostline.timeutil import format_ts, parse_ts
from frostline.webhooks_common import retry_delay_seconds

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def touched_deliveries(imp: _Importer) -> set[int]:
    """Delivery ids this import created or changed."""
    touched: set[int] = imp.__dict__.setdefault("_webhook_touched_deliveries", set())
    return touched


def _log_problems(delivery: Any, attempts: list[Any]) -> list[str]:
    problems: list[str] = []
    numbers = [int(attempt["attempt_no"]) for attempt in attempts]
    if numbers != list(range(1, len(attempts) + 1)):
        problems.append("attempt numbers are not contiguous from 1")
    if int(delivery["attempt_count"]) > len(attempts):
        problems.append("attempt_count exceeds the attempt log")
    stamps = [str(attempt["attempted_at"]) for attempt in attempts]
    if stamps != sorted(stamps) or (stamps and stamps[0] < str(delivery["created_at"])):
        problems.append("attempt stamps are out of order")
    if not attempts:
        if int(delivery["attempt_count"]) or str(delivery["last_attempt_at"]):
            problems.append("delivery claims attempts the log does not hold")
        if str(delivery["status"]) != "pending":
            problems.append(f"delivery is {delivery['status']} with no attempt log")
    return problems


def _problems(delivery: Any, attempts: list[Any]) -> list[str]:
    problems = _log_problems(delivery, attempts)
    if not attempts:
        return problems
    status = str(delivery["status"])
    latest = attempts[-1]
    if str(delivery["last_attempt_at"]) != str(latest["attempted_at"]):
        problems.append("last_attempt_at is not the latest attempt")
    if delivery["last_status_code"] != latest["status_code"]:
        problems.append("last_status_code is not the latest attempt's")
    requeued = status == "pending" and int(delivery["attempt_count"]) == 0
    expected_error = "" if requeued else str(latest["error"])
    if str(delivery["last_error"]) != expected_error:
        problems.append("last_error is not the latest attempt's")
    if status == "delivered":
        if str(latest["outcome"]) != "delivered":
            problems.append("delivered delivery's latest attempt did not succeed")
        if str(delivery["delivered_at"]) != str(latest["attempted_at"]):
            problems.append("delivered_at is not the successful attempt")
    elif any(str(attempt["outcome"]) == "delivered" for attempt in attempts):
        problems.append(f"{status} delivery holds a successful attempt")
    if status == "pending" and int(delivery["attempt_count"]) > 0:
        delay = retry_delay_seconds(int(delivery["attempt_count"]))
        expected_next = (
            format_ts(parse_ts(str(latest["attempted_at"])) + timedelta(seconds=delay))
            if delay is not None
            else ""
        )
        if str(delivery["next_attempt_at"]) != expected_next:
            problems.append("next_attempt_at is not the retry schedule")
    if (
        status == "pending"
        and int(delivery["attempt_count"]) == 0
        and str(delivery["next_attempt_at"])
    ):
        problems.append("unattempted delivery is scheduled in the future")
    return problems


def validate_webhook_coherence(imp: _Importer, subscription_rows: list[Any]) -> None:
    """Re-judge deliveries this import created or changed."""
    del subscription_rows  # touched deliveries are the scope
    for delivery_id in sorted(touched_deliveries(imp)):
        delivery = imp.conn.execute(
            "SELECT d.*, s.name AS subscription_name FROM webhook_deliveries d "
            "JOIN webhook_subscriptions s ON s.id = d.subscription_id WHERE d.id = ?",
            (delivery_id,),
        ).fetchone()
        if delivery is None:
            continue
        attempts = imp.conn.execute(
            "SELECT * FROM webhook_delivery_attempts WHERE delivery_id = ? ORDER BY attempt_no",
            (delivery_id,),
        ).fetchall()
        label = (
            f"webhook delivery {delivery['subscription_name']}/"
            f"{delivery['event_type']}@{delivery['created_at']}"
        )
        for problem in _problems(delivery, attempts):
            imp.errors.append({"entity": "webhook_deliveries", "key": label, "error": problem})
