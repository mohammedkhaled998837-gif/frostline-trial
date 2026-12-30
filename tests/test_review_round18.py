"""Adversarial review round 18: webhooks and audit chain export."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from frostline import audit_export, webhooks
from frostline import db as db_module
from frostline.errors import ConflictError, ValidationError
from frostline.webhooks_schema import apply_webhooks_schema
from test_audit_query import record_at


@pytest.fixture()
def wconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_webhooks_schema(conn)
    yield conn


def subscribe(conn: sqlite3.Connection, **kwargs: object) -> dict[str, Any]:
    defaults: dict[str, object] = {
        "name": "billing sync",
        "url": "https://example.com/hook",
        "event_prefixes": ("invoice",),
        "actor": "ops",
    }
    defaults.update(kwargs)
    return webhooks.create_subscription(conn, **defaults)  # type: ignore[arg-type]


class Sender:
    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, bytes, dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
        self.calls.append((url, body, dict(headers)))
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]


# --- webhooks: secret leakage -------------------------------------------------


def test_payload_detail_secrets_are_redacted_before_storage(
    wconn: sqlite3.Connection,
) -> None:
    subscribe(wconn)
    deliveries = webhooks.enqueue_event(
        wconn,
        "invoice.issued",
        entity="invoice",
        entity_id="INV-1",
        detail={
            "total_cents": 500,
            "api_token": "live-token-value",
            "nested": {"password": "hunter2-value"},
            "note": "receiver whsec_abcdefghijklmnopqrstuvwxyz0123456789",
        },
    )
    payload = deliveries[0]["payload"]
    assert payload["data"]["total_cents"] == 500
    assert payload["data"]["api_token"] == "***"
    assert payload["data"]["nested"]["password"] == "***"
    assert "whsec_abcdefghijklmnopqrstuvwxyz" not in json.dumps(payload)
    stored = wconn.execute("SELECT payload FROM webhook_deliveries").fetchone()["payload"]
    assert "live-token-value" not in stored
    assert "hunter2-value" not in stored


def test_enqueue_from_audit_redacts_detail(wconn: sqlite3.Connection) -> None:
    subscribe(wconn, event_prefixes=("*",))
    entry_id = record_at(
        wconn,
        "2026-12-20T08:00:00Z",
        action="invoice.issued",
        detail={"session_cookie": "cookie-value", "units": 3},
    )
    deliveries = webhooks.enqueue_from_audit(wconn, entry_id)
    assert deliveries[0]["payload"]["data"] == {"session_cookie": "***", "units": 3}


def test_sender_error_does_not_store_secret_material(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    sender = Sender(
        RuntimeError("POST failed whsec_abcdefghijklmnopqrstuvwxyz0123456789 sha256=" + "a" * 64)
    )
    report = webhooks.dispatch_due(wconn, sender=sender)
    error = report["results"][0]["error"]
    assert "whsec_abcdefghijklmnopqrstuvwxyz" not in error
    assert "a" * 64 not in error
    attempts = webhooks.delivery_attempts(wconn, 1)
    assert "whsec_abcdefghijklmnopqrstuvwxyz" not in attempts[0]["error"]


# --- webhooks: delivery races and retry budget --------------------------------


def test_concurrent_dispatch_sends_delivery_once(tmp_path: Path) -> None:
    path = tmp_path / "race.db"
    first = db_module.connect(path)
    second = db_module.connect(path)
    try:
        subscribe(first)
        webhooks.enqueue_event(first, "invoice.issued")
        inner = Sender(200)
        seen: dict[str, Any] = {}

        def reentrant(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
            # A second dispatcher running while the first send is in
            # flight must not send the same delivery again.
            seen["inner"] = webhooks.dispatch_due(second, sender=inner)
            return 200

        report = webhooks.dispatch_due(first, sender=reentrant)
        assert report["delivered"] == 1
        assert inner.calls == []
        assert seen["inner"]["attempted"] == 0
        assert len(webhooks.delivery_attempts(first, 1)) == 1
    finally:
        first.close()
        second.close()


def test_spent_retry_budget_is_not_sent_again(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    wconn.execute("UPDATE webhook_deliveries SET attempt_count = 6")
    wconn.commit()
    sender = Sender(200)
    report = webhooks.dispatch_due(wconn, sender=sender)
    assert sender.calls == []
    assert report["delivered"] == 0
    assert webhooks.get_delivery(wconn, 1)["status"] == "failed"


def test_sender_returning_non_int_status_is_transport_failure(
    wconn: sqlite3.Connection,
) -> None:
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    for bogus in (True, 200.5, "200"):
        wconn.execute(
            "UPDATE webhook_deliveries SET status = 'pending', attempt_count = 0, "
            "next_attempt_at = '', delivered_at = ''"
        )
        wconn.commit()
        report = webhooks.dispatch_due(wconn, sender=Sender(bogus))
        assert report["delivered"] == 0, bogus
        assert webhooks.get_delivery(wconn, 1)["status"] == "pending"


# --- webhooks: hostile inputs ---------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://@example.com/hook",
        "https://%31%32%37.0.0.1/hook",
        "https://example.com:0/hook",
        "https://exam ple.com/hook",
        "https://example.com\\@evil.example/hook",
    ],
)
def test_clean_url_rejects_parser_differentials(wconn: sqlite3.Connection, url: str) -> None:
    with pytest.raises(ValidationError):
        subscribe(wconn, url=url)


def test_star_prefix_does_not_skip_validating_the_rest(
    wconn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValidationError):
        subscribe(wconn, event_prefixes=("*", "BAD!!"))
    with pytest.raises(ValidationError):
        subscribe(wconn, event_prefixes=("invoice", "*", "also bad!"))


@pytest.mark.parametrize("moment", ["", 0, False, []])
def test_dispatch_falsy_now_is_typed_not_silently_now(
    wconn: sqlite3.Connection, moment: object
) -> None:
    with pytest.raises(ValidationError):
        webhooks.dispatch_due(wconn, sender=Sender(), now=moment)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        webhooks.delivery_stats(wconn, now=moment)  # type: ignore[arg-type]


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), "5", True])
def test_dispatch_timeout_is_validated(wconn: sqlite3.Connection, timeout: object) -> None:
    with pytest.raises(ValidationError):
        webhooks.dispatch_due(wconn, sender=Sender(), timeout=timeout)  # type: ignore[arg-type]


@pytest.mark.parametrize("moment", ["", 0, False])
def test_enqueue_falsy_occurred_at_is_typed(wconn: sqlite3.Connection, moment: object) -> None:
    subscribe(wconn)
    with pytest.raises(ValidationError):
        webhooks.enqueue_event(wconn, "invoice.issued", occurred_at=moment)  # type: ignore[arg-type]


def test_enqueue_hostile_detail_and_actor_are_typed(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    with pytest.raises(ValidationError):
        webhooks.enqueue_event(wconn, "invoice.issued", detail=[("a", 1)])  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        webhooks.enqueue_event(
            wconn,
            "invoice.issued",
            detail={"blob": object()},  # type: ignore[dict-item]
        )
    with pytest.raises(ValidationError):
        webhooks.enqueue_event(wconn, "invoice.issued", actor=123)  # type: ignore[arg-type]
    assert webhooks.list_deliveries(wconn) == []


def test_verify_signature_hostile_types_return_false() -> None:
    assert webhooks.verify_signature(123, b"body", "sha256=x") is False  # type: ignore[arg-type]
    assert webhooks.verify_signature("secret-secret-secret", "body", "sha256=x") is False  # type: ignore[arg-type]
    good = webhooks.sign_payload("secret-secret-secret", b"body")
    assert webhooks.verify_signature("secret-secret-secret", b"body", good) is True
    assert webhooks.verify_signature("secret-secret-secret", b"body", good.upper()) is False


def test_list_deliveries_subscription_id_is_typed(wconn: sqlite3.Connection) -> None:
    subscribe(wconn)
    webhooks.enqueue_event(wconn, "invoice.issued")
    with pytest.raises(ValidationError):
        webhooks.list_deliveries(wconn, subscription_id=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        webhooks.list_deliveries(wconn, subscription_id="1")  # type: ignore[arg-type]


# --- audit chain export ---------------------------------------------------------


@pytest.fixture()
def seeded(conn: sqlite3.Connection) -> sqlite3.Connection:
    record_at(conn, "2026-12-20T08:00:00Z", action="order.create")
    record_at(
        conn,
        "2026-12-20T09:00:00Z",
        action="order.ship",
        detail={"units": 12, "api_token": "sekrit-value"},
    )
    record_at(conn, "2026-12-21T10:00:00Z", action="order.deliver")
    return conn


def _export(conn: sqlite3.Connection, path: Path) -> list[str]:
    audit_export.export_chain(conn, path)
    return path.read_text(encoding="utf-8").splitlines()


def _rewrite(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_verify_rejects_extra_record_fields(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    lines = _export(seeded, target)
    record = json.loads(lines[1])
    record["approved_by"] = "mallory"
    lines[1] = json.dumps(record, sort_keys=True)
    _rewrite(target, lines)
    result = audit_export.verify_chain(target)
    assert result["ok"] is False


def test_verify_rejects_duplicate_json_keys(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    lines = _export(seeded, target)
    record = json.loads(lines[1])
    lines[1] = (
        '{"actor": "mallory", "actor": '
        + json.dumps(record["actor"])
        + ", "
        + json.dumps({k: v for k, v in record.items() if k != "actor"}, sort_keys=True)[1:]
    )
    _rewrite(target, lines)
    result = audit_export.verify_chain(target)
    assert result["ok"] is False


def test_verify_rejects_bool_seq_and_forged_manifest(
    seeded: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "audit.jsonl"
    lines = _export(seeded, target)
    manifest = json.loads(lines[0])
    manifest["genesis"] = "f" * 64
    manifest["filters"] = {"actor": "mallory"}
    lines[0] = json.dumps(manifest, sort_keys=True)
    record = json.loads(lines[1])
    record["seq"] = True
    lines[1] = json.dumps(record, sort_keys=True)
    _rewrite(target, lines)
    result = audit_export.verify_chain(target)
    assert result["ok"] is False
    problems = " ".join(p["problem"] for p in result["problems"])
    assert "genesis" in problems or "manifest" in problems


def test_verify_rejects_inconsistent_trailer(seeded: sqlite3.Connection, tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    lines = _export(seeded, target)
    trailer = json.loads(lines[-1])
    trailer["total_matching"] = 1
    trailer["truncated"] = True
    lines[-1] = json.dumps(trailer, sort_keys=True)
    _rewrite(target, lines)
    assert audit_export.verify_chain(target)["ok"] is False


def test_verify_against_db_detects_deleted_middle_record(
    seeded: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "audit.jsonl"
    lines = _export(seeded, target)
    # Drop the middle record and repair seq/prev_hash/trailer with the
    # hashes already visible in the file; against-db must still notice
    # a matching row is missing from the export.
    first = json.loads(lines[1])
    third = json.loads(lines[3])
    third["seq"] = 2
    third["prev_hash"] = first["hash"]
    third["hash"] = audit_export._record_hash(first["hash"], third)
    trailer = json.loads(lines[4])
    trailer["records"] = 2
    trailer["head_hash"] = third["hash"]
    _rewrite(
        target,
        [
            lines[0],
            lines[1],
            json.dumps(third, sort_keys=True),
            json.dumps(trailer, sort_keys=True),
        ],
    )
    result = audit_export.verify_chain(target, conn=seeded)
    assert result["ok"] is False


def test_verify_expected_head_hash_catches_truncation(
    seeded: sqlite3.Connection, tmp_path: Path
) -> None:
    target = tmp_path / "audit.jsonl"
    result = audit_export.export_chain(seeded, target)
    lines = target.read_text(encoding="utf-8").splitlines()
    second = json.loads(lines[2])
    trailer = json.loads(lines[-1])
    trailer["records"] = 2
    trailer["head_hash"] = second["hash"]
    _rewrite(target, [lines[0], lines[1], lines[2], json.dumps(trailer, sort_keys=True)])
    checked = audit_export.verify_chain(
        target,
        expected_head_hash=result["head_hash"],  # type: ignore[call-arg]
    )
    assert checked["ok"] is False


def test_export_redacts_deeply_nested_detail(conn: sqlite3.Connection, tmp_path: Path) -> None:
    record_at(
        conn,
        "2026-12-20T08:00:00Z",
        action="order.create",
        detail={"items": [[{"api_token": "deep-secret-value"}]]},
    )
    target = tmp_path / "audit.jsonl"
    audit_export.export_chain(conn, target)
    assert "deep-secret-value" not in target.read_text(encoding="utf-8")
    assert audit_export.verify_chain(target, conn=conn)["ok"] is True


def test_export_overwrite_does_not_follow_swapped_symlink(
    seeded: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "audit.jsonl"
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    real_select = audit_export._select

    def swap(*args: object, **kwargs: object) -> object:
        target.symlink_to(victim)
        return real_select(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(audit_export, "_select", swap)
    with pytest.raises(ConflictError):
        audit_export.export_chain(seeded, target, overwrite=True)
    assert victim.read_text(encoding="utf-8") == "keep me"
