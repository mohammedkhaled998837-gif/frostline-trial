"""Service tests for outbound webhook subscriptions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import timedelta

import pytest

from frostline import webhooks
from frostline.errors import (
    ConflictError,
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.timeutil import format_ts, now_ts, parse_ts
from frostline.webhooks_schema import apply_webhooks_schema


@pytest.fixture()
def wconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_webhooks_schema(conn)
    yield conn


class FakeSender:
    """Scripted sender: pops outcomes, records every call."""

    def __init__(self, *outcomes: int | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, bytes, dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
        self.calls.append((url, body, dict(headers)))
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def subscribe(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "name": "billing sync",
        "url": "https://example.com/hook",
        "event_prefixes": ("invoice", "lot"),
        "actor": "ops",
    }
    defaults.update(kwargs)
    return webhooks.create_subscription(conn, **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("webhook_delivery_attempts", "webhook_deliveries", "webhook_subscriptions"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    with pytest.raises(DatabaseError, match="webhook tables are missing"):
        subscribe(conn)
    apply_webhooks_schema(conn)
    apply_webhooks_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE webhook_deliveries")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_webhooks_schema(conn)


def test_create_shows_secret_once_and_stores_only_hash(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    secret = str(created["secret"])
    assert secret.startswith("whsec_")
    assert created["event_prefixes"] == ["invoice", "lot"]
    assert created["status"] == "active"
    digest = hashlib.sha256(secret.encode()).hexdigest()
    assert created["secret_fingerprint"] == digest[:12]
    row = wconn.execute("SELECT * FROM webhook_subscriptions").fetchone()
    assert row["secret_hash"] == digest
    assert secret not in str(dict(row))
    fetched = webhooks.get_subscription(wconn, int(created["id"]))  # type: ignore[arg-type]
    assert "secret" not in fetched
    assert "secret_hash" not in fetched
    audit = wconn.execute(
        "SELECT action FROM audit_log WHERE entity = 'webhook_subscription'"
    ).fetchall()
    assert [entry["action"] for entry in audit] == ["webhook.created"]


def test_create_validation(wconn: sqlite3.Connection) -> None:
    for bad_url in (
        "ftp://example.com/hook",
        "example.com/hook",
        "https://user:pass@example.com/hook",
        "https://example.com/hook#frag",
        "https://example.com:99999/hook",
        "https://exa mple.com/hook",
        "",
    ):
        with pytest.raises(ValidationError, match="url"):
            subscribe(wconn, url=bad_url)
    with pytest.raises(ValidationError, match="at least one event prefix"):
        subscribe(wconn, event_prefixes=())
    with pytest.raises(ValidationError, match="event prefix"):
        subscribe(wconn, event_prefixes=("Invoice Issued!",))
    with pytest.raises(ValidationError, match="secret must be"):
        subscribe(wconn, secret="short")
    created = subscribe(wconn, event_prefixes=("INVOICE.", "invoice", "lot.moved"))
    assert created["event_prefixes"] == ["invoice", "lot.moved"]
    with pytest.raises(ConflictError, match="already exists"):
        subscribe(wconn, name="Billing Sync")
    star = subscribe(wconn, name="everything", event_prefixes=("lot", "*"))
    assert star["event_prefixes"] == ["*"]


def test_pause_resume_and_rotate(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    sub_id = int(created["id"])  # type: ignore[arg-type]
    paused = webhooks.pause_subscription(wconn, sub_id, actor="ops")
    assert paused["status"] == "paused"
    assert webhooks.pause_subscription(wconn, sub_id)["status"] == "paused"  # idempotent
    assert webhooks.resume_subscription(wconn, sub_id)["status"] == "active"
    rotated = webhooks.rotate_secret(wconn, sub_id, secret="test-brand-new-secret-value")
    assert rotated["secret"] == "test-brand-new-secret-value"
    assert rotated["secret_fingerprint"] != created["secret_fingerprint"]
    with pytest.raises(NotFoundError, match="webhook subscription"):
        webhooks.pause_subscription(wconn, 999)
    actions = [
        entry["action"]
        for entry in wconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'webhook_subscription' ORDER BY id"
        )
    ]
    assert actions == [
        "webhook.created",
        "webhook.paused",
        "webhook.resumed",
        "webhook.secret_rotated",
    ]


def test_matches_event() -> None:
    assert webhooks.matches_event(("invoice",), "invoice.issued")
    assert webhooks.matches_event(("invoice",), "invoice")
    assert not webhooks.matches_event(("invoice",), "invoices.issued")
    assert webhooks.matches_event(("*",), "anything.at.all")
    assert not webhooks.matches_event(("lot.moved",), "lot.received")


def test_enqueue_matches_active_only(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    subscribe(wconn, name="all events", event_prefixes=("*",))
    paused = subscribe(wconn, name="paused one", event_prefixes=("invoice",))
    webhooks.pause_subscription(wconn, int(paused["id"]))  # type: ignore[arg-type]
    deliveries = webhooks.enqueue_event(
        wconn,
        "invoice.issued",
        entity="invoice",
        entity_id="INV-2026-0001",
        detail={"total_cents": 1200},
        actor="ops",
    )
    assert [d["subscription_name"] for d in deliveries] == ["billing sync", "all events"]
    assert deliveries[0]["status"] == "pending"
    assert deliveries[0]["payload"]["data"] == {"total_cents": 1200}
    assert webhooks.enqueue_event(wconn, "chamber.temperature_alert") != []
    assert len(webhooks.list_deliveries(wconn, status="pending")) == 3
    with pytest.raises(ValidationError, match="event_type"):
        webhooks.enqueue_event(wconn, "Not An Action")


def test_enqueue_from_audit(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    cursor = wconn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('ops', 'lot.moved', 'lot', 'LOT-1', '{\"to\": \"FZ-01\"}', ?)",
        (now_ts(),),
    )
    wconn.commit()
    deliveries = webhooks.enqueue_from_audit(wconn, int(cursor.lastrowid or 0))
    assert len(deliveries) == 1
    assert deliveries[0]["event_type"] == "lot.moved"
    assert deliveries[0]["payload"]["data"] == {"to": "FZ-01"}
    assert deliveries[0]["payload"]["actor"] == "ops"
    with pytest.raises(NotFoundError, match="audit entry"):
        webhooks.enqueue_from_audit(wconn, 999)


def test_dispatch_delivers_signed_payload(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    secret = str(created["secret"])
    webhooks.enqueue_event(wconn, "invoice.issued", entity="invoice", entity_id="INV-1")
    sender = FakeSender(204)
    report = webhooks.dispatch_due(wconn, sender=sender)
    assert report["attempted"] == 1
    assert report["delivered"] == 1
    url, body, headers = sender.calls[0]
    assert url == "https://example.com/hook"
    assert headers["X-Frostline-Event"] == "invoice.issued"
    assert webhooks.verify_signature(secret, body, headers["X-Frostline-Signature"])
    assert not webhooks.verify_signature(
        "wrong-secret-value-123", body, headers["X-Frostline-Signature"]
    )
    assert json.loads(body)["entity_id"] == "INV-1"
    delivery = webhooks.list_deliveries(wconn)[0]
    assert delivery["status"] == "delivered"
    assert delivery["delivered_at"]
    assert delivery["last_status_code"] == 204
    attempts = webhooks.delivery_attempts(wconn, int(delivery["id"]))  # type: ignore[arg-type]
    assert [(a["attempt_no"], a["outcome"]) for a in attempts] == [(1, "delivered")]
    # Nothing left due.
    assert webhooks.dispatch_due(wconn, sender=FakeSender())["attempted"] == 0


def test_retry_schedule_until_failed_then_requeue(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    moment = parse_ts(now_ts())
    sender = FakeSender(*([500] * webhooks.MAX_ATTEMPTS))
    for index, delay in enumerate(webhooks.RETRY_DELAYS_SECONDS):
        report = webhooks.dispatch_due(wconn, sender=sender, now=format_ts(moment))
        assert report["retried"] == 1
        delivery = webhooks.list_deliveries(wconn)[0]
        assert delivery["attempt_count"] == index + 1
        expected = format_ts(moment + timedelta(seconds=delay))
        assert delivery["next_attempt_at"] == expected
        # Not due a second early.
        early = format_ts(moment + timedelta(seconds=delay - 1))
        assert webhooks.dispatch_due(wconn, sender=sender, now=early)["attempted"] == 0
        moment = parse_ts(expected)
    report = webhooks.dispatch_due(wconn, sender=sender, now=format_ts(moment))
    assert report["failed"] == 1
    delivery = webhooks.list_deliveries(wconn)[0]
    assert delivery["status"] == "failed"
    assert delivery["attempt_count"] == webhooks.MAX_ATTEMPTS
    assert delivery["last_error"] == "receiver answered HTTP 500"
    attempts = webhooks.delivery_attempts(wconn, int(delivery["id"]))  # type: ignore[arg-type]
    assert len(attempts) == webhooks.MAX_ATTEMPTS

    requeued = webhooks.requeue_delivery(wconn, int(delivery["id"]), actor="ops")  # type: ignore[arg-type]
    assert requeued["status"] == "pending"
    assert requeued["attempt_count"] == 0
    report = webhooks.dispatch_due(wconn, sender=FakeSender(200), now=format_ts(moment))
    assert report["delivered"] == 1
    attempts = webhooks.delivery_attempts(wconn, int(delivery["id"]))  # type: ignore[arg-type]
    assert attempts[-1]["attempt_no"] == webhooks.MAX_ATTEMPTS + 1
    with pytest.raises(StateError, match="only failed"):
        webhooks.requeue_delivery(wconn, int(delivery["id"]))  # type: ignore[arg-type]


def test_transport_error_and_paused_skip(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    webhooks.enqueue_event(wconn, "lot.moved")
    report = webhooks.dispatch_due(wconn, sender=FakeSender(ConnectionError("refused")))
    assert report["retried"] == 1
    delivery = webhooks.list_deliveries(wconn)[0]
    assert delivery["last_status_code"] is None
    assert "ConnectionError: refused" in str(delivery["last_error"])
    # Paused subscriptions are skipped even when due.
    webhooks.pause_subscription(wconn, int(created["id"]))  # type: ignore[arg-type]
    later = format_ts(parse_ts(now_ts()) + timedelta(hours=1))
    assert webhooks.dispatch_due(wconn, sender=FakeSender(200), now=later)["attempted"] == 0
    webhooks.resume_subscription(wconn, int(created["id"]))  # type: ignore[arg-type]
    assert webhooks.dispatch_due(wconn, sender=FakeSender(200), now=later)["delivered"] == 1


def test_ping_preview_and_send_while_paused(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    sub_id = int(created["id"])  # type: ignore[arg-type]
    secret = str(created["secret"])
    preview = webhooks.preview_ping(wconn, sub_id)
    assert preview["payload"]["type"] == "webhook.ping"
    body = str(preview["body"]).encode()
    assert webhooks.verify_signature(secret, body, str(preview["signature"]))
    assert webhooks.list_deliveries(wconn) == []  # preview sends/queues nothing
    webhooks.pause_subscription(wconn, sub_id)
    sender = FakeSender(200)
    ping = webhooks.send_test_ping(wconn, sub_id, sender=sender, actor="ops")
    assert ping["outcome"] == "delivered"
    assert ping["event_type"] == "webhook.ping"
    assert len(sender.calls) == 1


def test_retry_delay_and_stats(wconn: sqlite3.Connection) -> None:
    assert webhooks.retry_delay_seconds(1) == 60
    assert webhooks.retry_delay_seconds(5) == 21600
    assert webhooks.retry_delay_seconds(6) is None
    with pytest.raises(ValidationError, match="attempt_count"):
        webhooks.retry_delay_seconds(0)
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    stats = webhooks.delivery_stats(wconn)
    assert stats["subscriptions"] == {"active": 1, "paused": 0}
    assert stats["deliveries"] == {"pending": 1, "delivered": 0, "failed": 0}
    assert stats["due_now"] == 1
    assert stats["max_attempts"] == webhooks.MAX_ATTEMPTS


def test_sign_payload_round_trip() -> None:
    body = webhooks.payload_bytes({"b": 1, "a": [2, 3]})
    assert body == b'{"a":[2,3],"b":1}'
    signature = webhooks.sign_payload("some-secret-value-123", body)
    assert signature.startswith("sha256=")
    assert webhooks.verify_signature("some-secret-value-123", body, signature)
    assert not webhooks.verify_signature("some-secret-value-123", body + b"x", signature)
    assert not webhooks.verify_signature("some-secret-value-123", body, "garbage")
