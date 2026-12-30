"""Shared pieces for webhook subscriptions and deliveries.

Payload building and signing live here so the subscription service
(``webhooks``) and the delivery engine (``webhooks_deliveries``)
share one definition of each rule; validation lives in
``webhooks_validation`` (re-exported below). This module was split
out when the unified service crossed the size cap.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from frostline.db import fetch_one
from frostline.errors import NotFoundError, ValidationError
from frostline.observability_logging import _redact
from frostline.timeutil import normalize_ts, now_ts

# A sender delivers one signed payload and returns the HTTP status
# code, raising on transport failure. Tests inject a fake; the
# default sender lives in webhooks_deliveries.
Sender = Callable[[str, bytes, Mapping[str, str], float], int]


def _scrub_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_secret_lookalikes(value)
    if isinstance(value, Mapping):
        scrubbed: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValidationError(f"detail keys must be text, got {key!r}")
            scrubbed[key] = _scrub_value(item)
        return scrubbed
    if isinstance(value, (list, tuple)):
        return [_scrub_value(item) for item in value]
    return value


def build_payload(
    event_type: str,
    *,
    entity: str = "",
    entity_id: object = "",
    detail: Mapping[str, Any] | None = None,
    actor: str = "",
    occurred_at: str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """The JSON body for one event, before canonical encoding.

    Detail is secret-redacted with the logging layer's rules before
    it is stored or sent: a webhook receiver is outside the
    building, so an audit detail naming a token must not ride along
    verbatim. Only ``None`` means "now" for ``occurred_at``.
    """
    if not isinstance(actor, str) or not isinstance(entity, str):
        raise ValidationError("actor and entity must be text")
    if isinstance(entity_id, bool) or not isinstance(entity_id, (str, int)):
        raise ValidationError(f"entity_id must be text or a whole number, got {entity_id!r}")
    if event_id is not None and (not isinstance(event_id, str) or not event_id):
        raise ValidationError(f"event_id must be non-empty text, got {event_id!r}")
    if detail is not None and not isinstance(detail, Mapping):
        raise ValidationError(f"detail must be a mapping, got {detail!r}")
    if occurred_at is not None and not isinstance(occurred_at, str):
        raise ValidationError(f"occurred_at must be a timestamp, got {occurred_at!r}")
    payload = {
        "id": event_id or secrets.token_hex(16),
        "type": clean_event_type(event_type),
        "created_at": (
            normalize_ts(occurred_at, field="occurred_at") if occurred_at is not None else now_ts()
        ),
        "actor": scrub_secret_lookalikes(actor),
        "entity": entity,
        "entity_id": scrub_secret_lookalikes(str(entity_id)),
        "data": _scrub_value(_redact(detail or {})),
    }
    try:
        payload_bytes(payload)
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValidationError(f"detail is not JSON-serializable: {exc}") from None
    return payload


def build_ping_payload(
    subscription: Mapping[str, Any], *, occurred_at: str | None = None
) -> dict[str, Any]:
    """The test-ping body for one subscription."""
    return build_payload(
        "webhook.ping",
        entity="webhook_subscription",
        entity_id=subscription["id"],
        detail={
            "subscription_id": subscription["id"],
            "name": subscription["name"],
            "message": "Frostline webhook test ping",
        },
        occurred_at=occurred_at,
    )


def payload_bytes(payload: Mapping[str, Any]) -> bytes:
    """Canonical JSON encoding: the exact bytes that get signed/sent."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_with_digest(digest: str, body: bytes) -> str:
    mac = hmac.new(bytes.fromhex(digest), body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


def sign_payload(secret: str, body: bytes) -> str:
    """Signature header value for ``body`` under ``secret``.

    The HMAC key is the SHA-256 digest of the secret, which is what
    Frostline stores; a receiver holding the secret derives the
    same digest, so the plaintext never needs to be kept to sign.
    """
    if not isinstance(secret, str) or not isinstance(body, (bytes, bytearray)):
        raise ValidationError("secret must be text and body must be bytes")
    return sign_with_digest(hash_secret(secret), bytes(body))


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """Whether ``signature`` is Frostline's signature of ``body``.

    Hostile types are simply not a valid signature, never a crash;
    the comparison itself is constant-time.
    """
    if not isinstance(secret, str) or not isinstance(body, (bytes, bytearray)):
        return False
    if not isinstance(signature, str):
        return False
    return hmac.compare_digest(sign_payload(secret, bytes(body)), signature.strip())


def retry_delay_seconds(attempt_count: int) -> int | None:
    """Backoff before the next attempt, or None when budget is spent.

    ``attempt_count`` is how many attempts have already failed, so
    after the first failure the next attempt waits
    ``RETRY_DELAYS_SECONDS[0]``.
    """
    if isinstance(attempt_count, bool) or not isinstance(attempt_count, int) or attempt_count < 1:
        raise ValidationError(
            f"attempt_count must be a positive whole number, got {attempt_count!r}"
        )
    if attempt_count >= MAX_ATTEMPTS:
        return None
    return RETRY_DELAYS_SECONDS[attempt_count - 1]


DELIVERY_SELECT = (
    "SELECT d.*, s.name AS subscription_name FROM webhook_deliveries d "
    "JOIN webhook_subscriptions s ON s.id = d.subscription_id"
)


def present_delivery(row: sqlite3.Row) -> dict[str, Any]:
    try:
        payload = json.loads(str(row["payload"]))
    except ValueError:
        raise ValidationError(f"delivery {row['id']} stored payload is not valid JSON") from None
    return {
        "id": int(row["id"]),
        "subscription_id": int(row["subscription_id"]),
        "subscription_name": str(row["subscription_name"]),
        "event_type": str(row["event_type"]),
        "entity": str(row["entity"]),
        "entity_id": str(row["entity_id"]),
        "payload": payload,
        "status": str(row["status"]),
        "attempt_count": int(row["attempt_count"]),
        "next_attempt_at": str(row["next_attempt_at"]),
        "last_attempt_at": str(row["last_attempt_at"]),
        "last_status_code": row["last_status_code"],
        "last_error": str(row["last_error"]),
        "created_at": str(row["created_at"]),
        "delivered_at": str(row["delivered_at"]),
    }


def delivery_row(conn: sqlite3.Connection, delivery_id: int) -> sqlite3.Row:
    if isinstance(delivery_id, bool) or not isinstance(delivery_id, int):
        raise ValidationError(f"delivery id must be a whole number, got {delivery_id!r}")
    row = fetch_one(conn, f"{DELIVERY_SELECT} WHERE d.id = ?", (delivery_id,))
    if row is None:
        raise NotFoundError("webhook delivery", delivery_id)
    return row


def insert_delivery(
    conn: sqlite3.Connection, subscription_id: int, payload: Mapping[str, Any], created: str
) -> int:
    cursor = conn.execute(
        "INSERT INTO webhook_deliveries (subscription_id, event_type, entity, "
        "entity_id, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            subscription_id,
            str(payload["type"]),
            str(payload["entity"]),
            str(payload["entity_id"]),
            payload_bytes(payload).decode("utf-8"),
            created,
        ),
    )
    return int(cursor.lastrowid or 0)


# Validation lives in ``webhooks_validation`` (split for size);
# re-exported here so callers see one webhooks common module.
from frostline.webhooks_validation import DEFAULT_TIMEOUT_SECONDS as DEFAULT_TIMEOUT_SECONDS  # noqa: E402, PLC0414
from frostline.webhooks_validation import DELIVERY_STATUSES as DELIVERY_STATUSES  # noqa: E402, PLC0414
from frostline.webhooks_validation import MAX_ATTEMPTS as MAX_ATTEMPTS  # noqa: E402, PLC0414
from frostline.webhooks_validation import RETRY_DELAYS_SECONDS as RETRY_DELAYS_SECONDS  # noqa: E402, PLC0414
from frostline.webhooks_validation import SECRET_PREFIX as SECRET_PREFIX  # noqa: E402, PLC0414
from frostline.webhooks_validation import SUBSCRIPTION_STATUSES as SUBSCRIPTION_STATUSES  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_event_type as clean_event_type  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_moment as clean_moment  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_prefixes as clean_prefixes  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_secret as clean_secret  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_timeout as clean_timeout  # noqa: E402, PLC0414
from frostline.webhooks_validation import clean_url as clean_url  # noqa: E402, PLC0414
from frostline.webhooks_validation import hash_secret as hash_secret  # noqa: E402, PLC0414
from frostline.webhooks_validation import matches_event as matches_event  # noqa: E402, PLC0414
from frostline.webhooks_validation import present_subscription as present_subscription  # noqa: E402, PLC0414
from frostline.webhooks_validation import scrub_secret_lookalikes as scrub_secret_lookalikes  # noqa: E402, PLC0414
from frostline.webhooks_validation import subscription_row as subscription_row  # noqa: E402, PLC0414
