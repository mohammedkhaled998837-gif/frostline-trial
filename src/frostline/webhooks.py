"""Outbound webhook subscriptions for domain events.

Operators register an endpoint plus the audit-action prefixes it
cares about (``invoice`` hears ``invoice.issued`` and
``invoice.voided``; ``*`` hears everything). Events are queued as
deliveries and dispatched with signed payloads; that engine lives
in ``webhooks_deliveries`` and subscription registration and
lifecycle in ``webhooks_subscriptions``, both re-exported here so
callers have one import. Validation, payload building, and signing
live in ``webhooks_common``.

The signing secret is shown exactly once, at creation or rotation,
and only its SHA-256 hash is stored. Signatures are HMAC-SHA256
keyed by that digest (see ``sign_payload``), so the plaintext
never needs to be kept to sign deliveries. Hashing at rest
protects the secret itself from reuse elsewhere; it does not make
a leaked database unable to forge signatures, which is inherent
to symmetric signing with key material in the database.

Pausing is a status flip, never a delete: queued deliveries stay
queued (dispatch skips them until resume) and the delivery log
keeps pointing at a real subscription.
"""

from __future__ import annotations

from frostline.webhooks_common import (
    Sender,
    build_payload,
    build_ping_payload,
    payload_bytes,
    retry_delay_seconds,
    sign_payload,
    verify_signature,
)
from frostline.webhooks_deliveries import (
    delivery_attempts,
    delivery_stats,
    dispatch_due,
    enqueue_event,
    enqueue_from_audit,
    get_delivery,
    list_deliveries,
    preview_ping,
    requeue_delivery,
    send_test_ping,
)
from frostline.webhooks_validation import (
    DELIVERY_STATUSES,
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    SECRET_PREFIX,
    SUBSCRIPTION_STATUSES,
    matches_event,
)

__all__ = [
    "DELIVERY_STATUSES",
    "MAX_ATTEMPTS",
    "RETRY_DELAYS_SECONDS",
    "SECRET_PREFIX",
    "SUBSCRIPTION_STATUSES",
    "Sender",
    "build_payload",
    "build_ping_payload",
    "create_subscription",
    "delivery_attempts",
    "delivery_stats",
    "dispatch_due",
    "enqueue_event",
    "enqueue_from_audit",
    "get_delivery",
    "get_subscription",
    "list_deliveries",
    "list_subscriptions",
    "matches_event",
    "pause_subscription",
    "payload_bytes",
    "preview_ping",
    "requeue_delivery",
    "resume_subscription",
    "retry_delay_seconds",
    "rotate_secret",
    "send_test_ping",
    "sign_payload",
    "verify_signature",
]

# Subscription registration and lifecycle live in
# webhooks_subscriptions (split for size); re-exported here so
# existing ``frostline.webhooks`` imports work.
from frostline.webhooks_subscriptions import (  # noqa: F401
    _audit,
    _set_status,
    create_subscription,
    get_subscription,
    list_subscriptions,
    pause_subscription,
    resume_subscription,
    rotate_secret,
)
