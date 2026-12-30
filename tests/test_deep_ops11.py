"""Deep boundary tests for webhooks and the audit hash chain.

Pins the exact retry ladder, prefix-matching geometry, signature
strictness, dispatch ordering and due-time inclusivity, chain
filter/truncation semantics, and summary window edges, plus seeded
model invariants for both subsystems.
"""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from frostline import audit_export, webhooks
from frostline.errors import StateError, ValidationError
from frostline.timeutil import format_ts, parse_ts
from frostline.webhooks_common import (
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    build_payload,
    clean_prefixes,
    clean_secret,
    clean_url,
    hash_secret,
    matches_event,
    payload_bytes,
    retry_delay_seconds,
    sign_payload,
    sign_with_digest,
    verify_signature,
)
from frostline.webhooks_schema import apply_webhooks_schema
from test_audit_query import record_at

T0 = "2026-12-26T10:00:00Z"


@pytest.fixture()
def wconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_webhooks_schema(conn)
    yield conn


class FakeSender:
    def __init__(self, *outcomes: int | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, bytes, dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
        self.calls.append((url, body, dict(headers)))
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def subscribe(conn: sqlite3.Connection, name: str = "sync", **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {
        "name": name,
        "url": "https://example.com/hook",
        "event_prefixes": ("invoice",),
        "actor": "ops",
    }
    defaults.update(kwargs)
    return webhooks.create_subscription(conn, **defaults)  # type: ignore[arg-type]


def queue_one(conn: sqlite3.Connection) -> int:
    deliveries = webhooks.enqueue_event(conn, "invoice.issued", entity="invoice", entity_id="INV-1")
    assert len(deliveries) == 1
    return int(deliveries[0]["id"])  # type: ignore[arg-type]


def shift(ts: str, seconds: int) -> str:
    return format_ts(parse_ts(ts) + timedelta(seconds=seconds))


@pytest.mark.parametrize(
    ("attempts", "delay"),
    [(1, 60), (2, 300), (3, 900), (4, 3600), (5, 21600)],
)
def test_retry_delay_exact_ladder(attempts: int, delay: int) -> None:
    assert retry_delay_seconds(attempts) == delay
    assert RETRY_DELAYS_SECONDS[attempts - 1] == delay


@pytest.mark.parametrize("attempts", [6, 7, 100])
def test_retry_delay_budget_spent(attempts: int) -> None:
    assert attempts >= MAX_ATTEMPTS
    assert retry_delay_seconds(attempts) is None


@pytest.mark.parametrize("bad", [0, -1, True, "2", 2.0, None])
def test_retry_delay_rejects_hostile_counts(bad: object) -> None:
    with pytest.raises(ValidationError):
        retry_delay_seconds(bad)  # type: ignore[arg-type]


def test_full_retry_ladder_then_failed(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    delivery_id = queue_one(wconn)
    moment = T0
    for step, delay in enumerate(RETRY_DELAYS_SECONDS, start=1):
        result = webhooks.dispatch_due(wconn, sender=FakeSender(500), now=moment)
        assert result["attempted"] == 1
        assert result["retried"] == 1
        delivery = webhooks.get_delivery(wconn, delivery_id)
        assert delivery["status"] == "pending"
        assert delivery["attempt_count"] == step
        assert delivery["next_attempt_at"] == shift(moment, delay)
        assert delivery["last_attempt_at"] == moment
        assert delivery["last_status_code"] == 500
        moment = shift(moment, delay)
    result = webhooks.dispatch_due(wconn, sender=FakeSender(500), now=moment)
    assert result["failed"] == 1
    delivery = webhooks.get_delivery(wconn, delivery_id)
    assert delivery["status"] == "failed"
    assert delivery["attempt_count"] == MAX_ATTEMPTS
    assert delivery["next_attempt_at"] == ""
    assert delivery["delivered_at"] == ""
    attempts = webhooks.delivery_attempts(wconn, delivery_id)
    assert [a["attempt_no"] for a in attempts] == [1, 2, 3, 4, 5, 6]
    assert all(a["outcome"] == "failed" for a in attempts)
    # A failed delivery is never attempted again on its own.
    assert (
        webhooks.dispatch_due(wconn, sender=FakeSender(200), now=shift(moment, 999999))["attempted"]
        == 0
    )


def test_dispatch_due_boundary_is_inclusive(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    queue_one(wconn)
    webhooks.dispatch_due(wconn, sender=FakeSender(503), now=T0)
    early = webhooks.dispatch_due(wconn, sender=FakeSender(200), now=shift(T0, 59))
    assert early["attempted"] == 0
    exact = webhooks.dispatch_due(wconn, sender=FakeSender(200), now=shift(T0, 60))
    assert exact["attempted"] == 1
    assert exact["delivered"] == 1


@pytest.mark.parametrize(
    ("code", "delivered"),
    [(199, False), (200, True), (204, True), (299, True), (300, False), (404, False)],
)
def test_status_code_delivery_boundary(
    wconn: sqlite3.Connection, code: int, delivered: bool
) -> None:
    subscribe(wconn)
    delivery_id = queue_one(wconn)
    result = webhooks.dispatch_due(wconn, sender=FakeSender(code), now=T0)
    assert result["delivered"] == (1 if delivered else 0)
    delivery = webhooks.get_delivery(wconn, delivery_id)
    assert delivery["status"] == ("delivered" if delivered else "pending")
    assert delivery["last_status_code"] == code
    if delivered:
        assert delivery["delivered_at"] == T0
        assert delivery["last_error"] == ""
    else:
        assert delivery["last_error"] == f"receiver answered HTTP {code}"


def test_sender_exception_error_is_bounded(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    delivery_id = queue_one(wconn)
    boom = ConnectionError("x" * 5000)
    webhooks.dispatch_due(wconn, sender=FakeSender(boom), now=T0)
    delivery = webhooks.get_delivery(wconn, delivery_id)
    assert delivery["last_status_code"] is None
    assert str(delivery["last_error"]).startswith("ConnectionError: ")
    assert len(str(delivery["last_error"])) == 500


def test_requeue_restarts_budget_but_not_numbering(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    delivery_id = queue_one(wconn)
    with pytest.raises(StateError):
        webhooks.requeue_delivery(wconn, delivery_id)
    moment = T0
    for delay in (*RETRY_DELAYS_SECONDS, 0):
        webhooks.dispatch_due(wconn, sender=FakeSender(500), now=moment)
        moment = shift(moment, delay)
    assert webhooks.get_delivery(wconn, delivery_id)["status"] == "failed"
    requeued = webhooks.requeue_delivery(wconn, delivery_id, actor="ops")
    assert requeued["status"] == "pending"
    assert requeued["attempt_count"] == 0
    assert requeued["next_attempt_at"] == ""
    assert requeued["last_error"] == ""
    webhooks.dispatch_due(wconn, sender=FakeSender(200), now=moment)
    attempts = webhooks.delivery_attempts(wconn, delivery_id)
    assert [a["attempt_no"] for a in attempts] == [1, 2, 3, 4, 5, 6, 7]
    assert attempts[-1]["outcome"] == "delivered"
    with pytest.raises(StateError):
        webhooks.requeue_delivery(wconn, delivery_id)


@pytest.mark.parametrize(
    ("prefixes", "event", "expected"),
    [
        (("invoice",), "invoice", True),
        (("invoice",), "invoice.issued", True),
        (("invoice",), "invoice.issued.late", True),
        (("invoice",), "invoice2.issued", False),
        (("invoic",), "invoice.issued", False),
        (("invoice.issued",), "invoice", False),
        (("invoice.issued",), "invoice.issued", True),
        (("invoice.issued",), "invoice.issuedx", False),
        (("*",), "anything.at.all", True),
        ((), "invoice.issued", False),
        (("lot", "invoice"), "invoice.voided", True),
        (("Invoice",), "invoice.issued", False),
    ],
)
def test_matches_event_geometry(prefixes: tuple[str, ...], event: str, expected: bool) -> None:
    assert matches_event(prefixes, event) is expected


def test_clean_prefixes_normalises_and_bounds() -> None:
    assert clean_prefixes([" Lot. ", "invoice", "LOT", "invoice.issued"]) == (
        "invoice",
        "invoice.issued",
        "lot",
    )
    assert clean_prefixes(["invoice", "*"]) == ("*",)
    assert clean_prefixes([f"e{i}" for i in range(20)]) == tuple(sorted(f"e{i}" for i in range(20)))
    with pytest.raises(ValidationError):
        clean_prefixes([f"e{i}" for i in range(21)])
    with pytest.raises(ValidationError):
        clean_prefixes([])
    with pytest.raises(ValidationError):
        clean_prefixes("invoice")


@pytest.mark.parametrize("bad", ["", " ", "1abc", "a..b", "a b", "-a", "_a", "a-", "a.*", 7])
def test_clean_prefixes_rejects_malformed(bad: object) -> None:
    with pytest.raises(ValidationError):
        clean_prefixes([bad])


def test_enqueue_matching_matrix(wconn: sqlite3.Connection) -> None:
    subscribe(wconn, "broad", event_prefixes=("invoice",))
    subscribe(wconn, "narrow", event_prefixes=("invoice.issued",))
    subscribe(wconn, "all", event_prefixes=("*",))
    subscribe(wconn, "lots", event_prefixes=("lot",))
    issued = webhooks.enqueue_event(wconn, "invoice.issued")
    assert sorted(str(d["subscription_name"]) for d in issued) == ["all", "broad", "narrow"]
    cancelled = webhooks.enqueue_event(wconn, "invoice.cancelled")
    assert sorted(str(d["subscription_name"]) for d in cancelled) == ["all", "broad"]
    received = webhooks.enqueue_event(wconn, "lot.received")
    assert sorted(str(d["subscription_name"]) for d in received) == ["all", "lots"]
    assert webhooks.enqueue_event(wconn, "chamber.alarm") != []
    only_all = webhooks.enqueue_event(wconn, "chamber.alarm")
    assert [str(d["subscription_name"]) for d in only_all] == ["all"]


def test_paused_skips_enqueue_and_dispatch_but_not_ping(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    sub_id = int(created["id"])  # type: ignore[arg-type]
    queued = queue_one(wconn)
    webhooks.pause_subscription(wconn, sub_id, actor="ops")
    assert webhooks.enqueue_event(wconn, "invoice.issued") == []
    assert webhooks.dispatch_due(wconn, sender=FakeSender(200), now=T0)["attempted"] == 0
    ping = webhooks.send_test_ping(wconn, sub_id, sender=FakeSender(200))
    assert ping["outcome"] == "delivered"
    assert webhooks.get_delivery(wconn, queued)["status"] == "pending"
    webhooks.resume_subscription(wconn, sub_id, actor="ops")
    result = webhooks.dispatch_due(wconn, sender=FakeSender(200), now=T0)
    assert result["delivered"] == 1


def test_signature_round_trip_and_strictness() -> None:
    secret = "test-whsec-secret-0123456789"
    body = b'{"type":"invoice.issued"}'
    signature = sign_payload(secret, body)
    assert signature.startswith("sha256=")
    assert verify_signature(secret, body, signature)
    assert verify_signature(secret, body, f"  {signature}  ")
    assert not verify_signature(secret, body + b" ", signature)
    assert not verify_signature("whsec_other-secret-0123456789", body, signature)
    assert not verify_signature(secret, body, signature.upper().replace("SHA256=", "sha256="))
    assert not verify_signature(secret, body, signature.removeprefix("sha256="))
    assert not verify_signature(secret, body, "")
    assert not verify_signature(secret, body, None)  # type: ignore[arg-type]
    assert sign_payload(secret, b"") != signature
    assert sign_payload(secret, body) == sign_with_digest(hash_secret(secret), body)


def test_payload_bytes_are_canonical() -> None:
    left = payload_bytes({"b": 1, "a": {"y": [1, 2], "x": "é"}})
    right = payload_bytes({"a": {"x": "é", "y": [1, 2]}, "b": 1})
    assert left == right
    assert left == b'{"a":{"x":"\\u00e9","y":[1,2]},"b":1}'


def test_build_payload_normalises_and_copies() -> None:
    detail = {"units": 3}
    payload = build_payload(
        "Invoice.Issued",
        entity="invoice",
        entity_id=42,
        detail=detail,
        actor="ops",
        occurred_at="2026-12-26T12:00:00+02:00",
        event_id="evt-1",
    )
    assert payload["type"] == "invoice.issued"
    assert payload["entity_id"] == "42"
    assert payload["created_at"] == T0
    assert payload["id"] == "evt-1"
    detail["units"] = 99
    assert payload["data"] == {"units": 3}
    with pytest.raises(ValidationError):
        build_payload("not an event")


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/hook",
        "https:///hook",
        "https://user:pass@example.com/hook",
        "https://example.com/hook#frag",
        "https://example.com:65536/hook",
        "https://exam ple.com/hook",
        "",
        42,
    ],
)
def test_clean_url_rejects(url: object) -> None:
    with pytest.raises(ValidationError):
        clean_url(url)


def test_clean_url_boundaries() -> None:
    assert clean_url("  HTTPS://Example.COM:65535/hook  ") == "HTTPS://Example.COM:65535/hook"
    longest = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
    assert clean_url(longest) == longest
    with pytest.raises(ValidationError):
        clean_url(longest + "a")


def test_clean_secret_boundaries() -> None:
    assert clean_secret("a" * 16) == "a" * 16
    assert clean_secret("a" * 256) == "a" * 256
    generated = clean_secret(None)
    assert generated.startswith("whsec_") and len(generated) > 40
    for bad in ("a" * 15, "a" * 257, "has space in it ok?", 123):
        with pytest.raises(ValidationError):
            clean_secret(bad)


def test_dispatch_order_and_limit(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    ids = [queue_one(wconn) for _ in range(3)]
    sender = FakeSender(200, 200, 200)
    first = webhooks.dispatch_due(wconn, sender=sender, now=T0, limit=2)
    assert [r["delivery_id"] for r in first["results"]] == ids[:2]
    assert [c[2]["X-Frostline-Delivery"] for c in sender.calls] == [str(i) for i in ids[:2]]
    second = webhooks.dispatch_due(wconn, sender=sender, now=T0, limit=2)
    assert [r["delivery_id"] for r in second["results"]] == ids[2:]
    with pytest.raises(ValidationError):
        webhooks.dispatch_due(wconn, sender=sender, now=T0, limit=0)
    with pytest.raises(ValidationError):
        webhooks.dispatch_due(wconn, sender=sender, now=T0, limit=1001)


def test_delivery_stats_due_boundary(wconn: sqlite3.Connection) -> None:
    created = subscribe(wconn)
    queue_one(wconn)
    webhooks.dispatch_due(wconn, sender=FakeSender(500), now=T0)
    assert webhooks.delivery_stats(wconn, now=shift(T0, 59))["due_now"] == 0
    assert webhooks.delivery_stats(wconn, now=shift(T0, 60))["due_now"] == 1
    webhooks.pause_subscription(wconn, int(created["id"]), actor="ops")  # type: ignore[arg-type]
    stats = webhooks.delivery_stats(wconn, now=shift(T0, 60))
    assert stats["due_now"] == 0
    assert stats["subscriptions"] == {"active": 0, "paused": 1}
    assert stats["deliveries"] == {"pending": 1, "delivered": 0, "failed": 0}
    assert stats["retry_delays_seconds"] == list(RETRY_DELAYS_SECONDS)


def test_list_deliveries_pagination_tiles(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    ids = [queue_one(wconn) for _ in range(5)]
    webhooks.dispatch_due(wconn, sender=FakeSender(200), now=T0, limit=1)
    page1 = webhooks.list_deliveries(wconn, limit=2, offset=0)
    page2 = webhooks.list_deliveries(wconn, limit=2, offset=2)
    page3 = webhooks.list_deliveries(wconn, limit=2, offset=4)
    seen = [int(d["id"]) for d in (*page1, *page2, *page3)]  # type: ignore[arg-type]
    assert seen == sorted(ids, reverse=True)
    delivered = webhooks.list_deliveries(wconn, status="delivered")
    assert [int(d["id"]) for d in delivered] == [ids[0]]  # type: ignore[arg-type]
    assert len(webhooks.list_deliveries(wconn, status="pending")) == 4


def test_seeded_enqueue_dispatch_invariant(wconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    domains = ["invoice", "lot", "chamber", "order"]
    subs: list[tuple[str, ...]] = []
    for index in range(12):
        prefixes = tuple(rng.sample(domains, rng.randint(1, 3)))
        subs.append(prefixes)
        subscribe(wconn, f"sub-{index}", event_prefixes=prefixes)
    expected = 0
    for _ in range(60):
        event = f"{rng.choice(domains)}.{rng.choice(['created', 'issued', 'voided'])}"
        expected += sum(1 for prefixes in subs if matches_event(prefixes, event))
        webhooks.enqueue_event(wconn, event)
    stats = webhooks.delivery_stats(wconn, now=T0)
    assert stats["deliveries"]["pending"] == expected
    result = webhooks.dispatch_due(wconn, sender=FakeSender(), now=T0, limit=1000)
    assert result["attempted"] == expected
    assert result["delivered"] == expected
    assert webhooks.delivery_stats(wconn, now=T0)["deliveries"]["delivered"] == expected


def seed_audit(conn: sqlite3.Connection, count: int = 5) -> None:
    for index in range(count):
        record_at(
            conn,
            f"2026-12-2{index}T08:00:00Z",
            actor=f"ops-{index % 2}",
            action="order.create" if index % 2 == 0 else "order.ship",
            entity="order",
            entity_id=f"ORD-{index}",
        )


def test_chain_truncation_exact_edges(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_audit(conn)
    cut = audit_export.export_chain(conn, tmp_path / "cut.jsonl", limit=2)
    assert (cut["records"], cut["total_matching"], cut["truncated"]) == (2, 5, True)
    trailer = json.loads((tmp_path / "cut.jsonl").read_text().splitlines()[-1])
    assert trailer["records"] == 2 and trailer["truncated"] is True
    assert audit_export.verify_chain(tmp_path / "cut.jsonl")["ok"] is True
    exact = audit_export.export_chain(conn, tmp_path / "exact.jsonl", limit=5)
    assert (exact["records"], exact["truncated"]) == (5, False)
    assert exact["head_hash"] != cut["head_hash"]
    with pytest.raises(ValidationError):
        audit_export.export_chain(conn, tmp_path / "zero.jsonl", limit=0)
    with pytest.raises(ValidationError):
        audit_export.export_chain(conn, tmp_path / "huge.jsonl", limit=100001)


def test_chain_filters_and_window_edges(conn: sqlite3.Connection, tmp_path: Path) -> None:
    seed_audit(conn)
    by_actor = audit_export.export_chain(conn, tmp_path / "a.jsonl", actor="ops-0")
    assert by_actor["records"] == 3
    prefix = audit_export.export_chain(conn, tmp_path / "b.jsonl", actor_prefix="ops-")
    assert prefix["records"] == 5
    shouty = audit_export.export_chain(conn, tmp_path / "c.jsonl", actor_prefix="OPS-")
    assert shouty["records"] == 0
    action = audit_export.export_chain(conn, tmp_path / "d.jsonl", action_prefix="order.s")
    assert action["records"] == 2
    entity = audit_export.export_chain(
        conn, tmp_path / "e.jsonl", entity="ORDER", entity_id="ORD-3"
    )
    assert entity["records"] == 1
    window = audit_export.export_chain(
        conn,
        tmp_path / "f.jsonl",
        since="2026-12-21T08:00:00Z",
        until="2026-12-23T08:00:00Z",
    )
    assert window["records"] == 3  # both boundary instants inclusive
    bare_day = audit_export.export_chain(conn, tmp_path / "g.jsonl", until="2026-12-21")
    assert bare_day["records"] == 2
    with pytest.raises(ValidationError):
        audit_export.export_chain(conn, tmp_path / "h.jsonl", actor="ops-0", actor_prefix="ops-")


def _exported(conn: sqlite3.Connection, tmp_path: Path) -> tuple[Path, list[str]]:
    seed_audit(conn, 3)
    target = tmp_path / "chain.jsonl"
    audit_export.export_chain(conn, target)
    return target, target.read_text(encoding="utf-8").splitlines()


def _verify_lines(tmp_path: Path, lines: list[str]) -> dict[str, object]:
    target = tmp_path / "tampered.jsonl"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return audit_export.verify_chain(target)


def test_chain_verify_detects_reorder_and_duplicate(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _, lines = _exported(conn, tmp_path)
    swapped = [lines[0], lines[2], lines[1], lines[3], lines[4]]
    result = _verify_lines(tmp_path, swapped)
    assert result["ok"] is False
    assert any("seq gap" in str(p["problem"]) for p in result["problems"])  # type: ignore[union-attr]
    duplicated = [lines[0], lines[1], lines[1], lines[2], lines[3], lines[4]]
    result = _verify_lines(tmp_path, duplicated)
    assert result["ok"] is False
    problems = " ".join(str(p["problem"]) for p in result["problems"])  # type: ignore[union-attr]
    assert "not increasing" in problems


def test_chain_verify_detects_trailer_and_manifest_tampering(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _, lines = _exported(conn, tmp_path)
    trailer = json.loads(lines[-1])
    trailer["records"] = 99
    result = _verify_lines(tmp_path, [*lines[:-1], json.dumps(trailer)])
    assert result["ok"] is False
    trailer = json.loads(lines[-1])
    trailer["head_hash"] = "f" * 64
    result = _verify_lines(tmp_path, [*lines[:-1], json.dumps(trailer)])
    assert any("head_hash" in str(p["problem"]) for p in result["problems"])  # type: ignore[union-attr]
    manifest = json.loads(lines[0])
    manifest["version"] = 2
    result = _verify_lines(tmp_path, [json.dumps(manifest), *lines[1:]])
    assert result["ok"] is False
    result = _verify_lines(tmp_path, lines[1:])
    assert result["ok"] is False
    result = _verify_lines(tmp_path, [*lines, lines[1]])
    assert any("after trailer" in str(p["problem"]) for p in result["problems"])  # type: ignore[union-attr]
    blank = [lines[0], "", *lines[1:]]
    result = _verify_lines(tmp_path, blank)
    assert any("not valid JSON" in str(p["problem"]) for p in result["problems"])  # type: ignore[union-attr]


def test_summary_windows_and_tie_order(conn: sqlite3.Connection) -> None:
    record_at(conn, "2026-12-20T23:59:59Z", actor="amy", action="lot.move")
    record_at(conn, "2026-12-21T00:00:00Z", actor="bob", action="lot.move")
    record_at(conn, "2026-12-21T12:00:00Z", actor="amy", action="lot.count")
    record_at(conn, "2026-12-22T00:00:00Z", actor="amy", action="invoice.issued")
    day = audit_export.summary_by_action(conn, since="2026-12-21", until="2026-12-21")
    assert day["total_entries"] == 2
    assert day["first_at"] == "2026-12-21T00:00:00Z"
    assert day["last_at"] == "2026-12-21T12:00:00Z"
    whole = audit_export.summary_by_action(conn)
    assert whole["total_entries"] == 4
    assert whole["by_action"] == [
        {"action": "lot.move", "entries": 2},
        {"action": "invoice.issued", "entries": 1},
        {"action": "lot.count", "entries": 1},
    ]
    assert whole["by_actor"][0] == {"actor": "amy", "entries": 3}
    scoped = audit_export.summary_by_action(conn, actor="amy", action_prefix="lot.")
    assert scoped["total_entries"] == 2
    empty = audit_export.summary_by_action(conn, actor="nobody")
    assert empty["total_entries"] == 0
    assert empty["first_at"] is None and empty["last_at"] is None
    assert empty["by_action"] == []


def test_seeded_chain_invariant(conn: sqlite3.Connection, tmp_path: Path) -> None:
    rng = random.Random(1123)
    actors = ["amy", "bob", "cy"]
    actions = ["lot.move", "lot.count", "invoice.issued", "order.ship"]
    for index in range(60):
        record_at(
            conn,
            f"2026-12-{(index % 28) + 1:02d}T{index % 24:02d}:00:00Z",
            actor=rng.choice(actors),
            action=rng.choice(actions),
            entity="lot",
            entity_id=f"L-{index}",
            detail={"n": index},
        )
    target = tmp_path / "seeded.jsonl"
    result = audit_export.export_chain(conn, target, action_prefix="lot.")
    expected = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE substr(action, 1, 4) = 'lot.'"
    ).fetchone()[0]
    assert result["records"] == expected == result["total_matching"]
    verified = audit_export.verify_chain(target, conn)
    assert verified["ok"] is True
    assert verified["head_hash"] == result["head_hash"]
    # Independently recompute the head hash from the file alone.
    prev = "0" * 64
    for raw in target.read_text(encoding="utf-8").splitlines()[1:-1]:
        record = json.loads(raw)
        body = {
            field: record[field]
            for field in ("id", "actor", "action", "entity", "entity_id", "detail", "created_at")
        }
        canonical = json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        prev = hashlib.sha256(prev.encode() + b"\n" + canonical).hexdigest()
        assert record["hash"] == prev
    assert prev == result["head_hash"]
