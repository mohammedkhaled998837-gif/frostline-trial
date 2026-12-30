"""Snapshot v16 completeness: webhook subscriptions and deliveries."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, transfer, webhooks
from frostline.errors import ValidationError
from frostline.webhooks_common import hash_secret, payload_bytes

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
SECRET = "test-whsec-erpsecret1234567890"
ENTITIES = (
    "webhook_subscriptions",
    "webhook_deliveries",
    "webhook_delivery_attempts",
)


def _payload(event_type: str, entity: str, entity_id: str, event_id: str, at: str) -> str:
    body = webhooks.build_payload(
        event_type,
        entity=entity,
        entity_id=entity_id,
        detail={"reference": entity_id},
        actor="ops",
        occurred_at=at,
        event_id=event_id,
    )
    return payload_bytes(body).decode("utf-8")


def seed_ops11(conn: sqlite3.Connection) -> None:
    erp_hash = hash_secret(SECRET)
    audit_hash = hash_secret("test-whsec-auditsecret1234567")
    conn.executemany(
        "INSERT INTO webhook_subscriptions (id, name, url, secret_prefix, "
        "secret_hash, event_prefixes, status, created_at, created_by, "
        "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                "ERP hook",
                "https://erp.example.com/hooks",
                erp_hash[:12],
                erp_hash,
                "invoice,lot",
                "active",
                "2026-12-01T09:00:00Z",
                "ops",
                "2026-12-01T09:00:00Z",
                "ops",
            ),
            (
                2,
                "Audit sink",
                "https://audit.example.com/in",
                audit_hash[:12],
                audit_hash,
                "*",
                "paused",
                "2026-12-02T09:00:00Z",
                "ops",
                "2026-12-10T09:00:00Z",
                "lee",
            ),
        ],
    )
    deliveries = [
        (
            1,
            1,
            "invoice.issued",
            "invoice",
            "INV-2026-0001",
            _payload("invoice.issued", "invoice", "INV-2026-0001", "evt-1", "2026-12-20T10:00:00Z"),
            "delivered",
            1,
            "",
            "2026-12-20T10:01:00Z",
            200,
            "",
            "2026-12-20T10:00:10Z",
            "2026-12-20T10:01:00Z",
        ),
        (
            2,
            1,
            "lot.moved",
            "lot",
            "LOT-9",
            _payload("lot.moved", "lot", "LOT-9", "evt-2", "2026-12-25T10:00:00Z"),
            "pending",
            2,
            "2026-12-25T10:06:10Z",
            "2026-12-25T10:01:10Z",
            None,
            "ConnectionError: refused",
            "2026-12-25T10:00:10Z",
            "",
        ),
        (
            3,
            2,
            "webhook.ping",
            "webhook_subscription",
            "2",
            _payload("webhook.ping", "webhook_subscription", "2", "evt-3", "2026-12-26T09:00:00Z"),
            "pending",
            0,
            "",
            "",
            None,
            "",
            "2026-12-26T09:00:00Z",
            "",
        ),
        (
            4,
            1,
            "invoice.voided",
            "invoice",
            "INV-2026-0002",
            _payload("invoice.voided", "invoice", "INV-2026-0002", "evt-4", "2026-12-18T10:00:00Z"),
            "failed",
            6,
            "",
            "2026-12-18T16:31:00Z",
            503,
            "receiver answered HTTP 503",
            "2026-12-18T10:00:10Z",
            "",
        ),
    ]
    conn.executemany(
        "INSERT INTO webhook_deliveries (id, subscription_id, event_type, "
        "entity, entity_id, payload, status, attempt_count, "
        "next_attempt_at, last_attempt_at, last_status_code, last_error, "
        "created_at, delivered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
        "?, ?, ?, ?)",
        deliveries,
    )
    attempts = [
        (1, 1, 1, "delivered", 200, "", "2026-12-20T10:01:00Z"),
        (2, 2, 1, "failed", 500, "receiver answered HTTP 500", "2026-12-25T10:00:10Z"),
        (3, 2, 2, "failed", None, "ConnectionError: refused", "2026-12-25T10:01:10Z"),
    ]
    failed_stamps = [
        "2026-12-18T10:00:10Z",
        "2026-12-18T10:01:10Z",
        "2026-12-18T10:06:10Z",
        "2026-12-18T10:21:10Z",
        "2026-12-18T11:21:10Z",
        "2026-12-18T16:31:00Z",
    ]
    attempts += [
        (3 + number, 4, number, "failed", 503, "receiver answered HTTP 503", stamp)
        for number, stamp in enumerate(failed_stamps, start=1)
    ]
    conn.executemany(
        "INSERT INTO webhook_delivery_attempts (id, delivery_id, "
        "attempt_no, outcome, status_code, error, attempted_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        attempts,
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def test_snapshot_v16_round_trip_ops11(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("webhook_subscriptions", 2),
        ("webhook_deliveries", 4),
        ("webhook_delivery_attempts", 9),
    ):
        assert snapshot["counts"][entity] == count, entity
    # Credential material never leaves in a snapshot.
    document = str(snapshot)
    assert "secret_hash" not in document
    assert SECRET not in document
    assert hash_secret(SECRET) not in document
    erp = next(r for r in snapshot["webhook_subscriptions"] if r["name"] == "ERP hook")
    assert erp["secret_prefix"] == hash_secret(SECRET)[:12]
    assert erp["status"] == "active"

    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["webhook_subscriptions"]["created"] == 2
        assert summary["counts"]["webhook_deliveries"]["created"] == 4
        assert summary["counts"]["webhook_delivery_attempts"]["created"] == 9

        restored = interchange.export_snapshot(fresh)
        # Delivery history round-trips exactly; subscriptions
        # restore paused, because their secret did not travel.
        for entity in ("webhook_deliveries", "webhook_delivery_attempts"):
            assert restored[entity] == snapshot[entity], entity
        statuses = {r["name"]: r["status"] for r in restored["webhook_subscriptions"]}
        assert statuses == {"ERP hook": "paused", "Audit sink": "paused"}
        hashes = {
            row[0]: row[1]
            for row in fresh.execute("SELECT name, secret_hash FROM webhook_subscriptions")
        }
        assert hashes["ERP hook"] != hash_secret(SECRET)
        report = backup_module.doctor(fresh, now=NOW)
        names = {finding["check"] for finding in report["findings"]}
        assert "webhook_secret_not_restored" in names
        assert "webhook_incoherent" not in names

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["webhook_subscriptions"]["updated"] == 2
        assert converged["counts"]["webhook_deliveries"]["updated"] == 4
        assert converged["counts"]["webhook_delivery_attempts"]["updated"] == 9
        # Reconciliation does not reactivate a restored secret.
        statuses = {
            row[0]: row[1]
            for row in fresh.execute("SELECT name, status FROM webhook_subscriptions")
        }
        assert statuses["ERP hook"] == "paused"

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["webhook_subscriptions"]["skipped"] == 2
        assert skipped["counts"]["webhook_deliveries"]["skipped"] == 4
        assert skipped["counts"]["webhook_delivery_attempts"]["skipped"] == 9

        # Rotating the secret clears the doctor warning.
        erp_id = int(
            fresh.execute(
                "SELECT id FROM webhook_subscriptions WHERE name = 'ERP hook'"
            ).fetchone()[0]
        )
        webhooks.rotate_secret(fresh, erp_id, actor="ops")
        audit_id = int(
            fresh.execute(
                "SELECT id FROM webhook_subscriptions WHERE name = 'Audit sink'"
            ).fetchone()[0]
        )
        webhooks.rotate_secret(fresh, audit_id, actor="ops")
        report = backup_module.doctor(fresh, now=NOW)
        names = {finding["check"] for finding in report["findings"]}
        assert "webhook_secret_not_restored" not in names
    finally:
        fresh.close()


def test_live_secret_survives_reconciliation(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)
    summary = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    row = conn.execute(
        "SELECT status, secret_hash FROM webhook_subscriptions WHERE name = 'ERP hook'"
    ).fetchone()
    assert row[0] == "active"
    assert row[1] == hash_secret(SECRET)
    preview = webhooks.preview_ping(conn, 1)
    assert preview["signature"] == webhooks.sign_payload(SECRET, preview["body"].encode("utf-8"))


def test_snapshot_v15_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 15,
        "customers": [{"code": "ACME", "name": "Acme", "billing_terms_days": 30}],
    }
    summary = interchange.import_snapshot(conn, document)
    assert summary["applied"] is True, summary["errors"]
    for entity in ENTITIES:
        assert summary["counts"][entity]["created"] == 0


def _rejected(conn: sqlite3.Connection, snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is False
    return " ".join(error["error"] for error in summary["errors"])


def _rejected_fresh(snapshot: dict, mutate) -> str:  # type: ignore[no-untyped-def]
    document = copy.deepcopy(snapshot)
    mutate(document)
    fresh = db_module.connect(":memory:")
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops11_subscription_guards(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def smuggle_hash(document: dict) -> None:
        document["webhook_subscriptions"][0]["secret_hash"] = "a" * 64

    assert "credential material" in rejected(smuggle_hash)

    def smuggle_secret(document: dict) -> None:
        document["webhook_subscriptions"][0]["name"] = "whsec_abcdefgh12345678"

    assert "credential material" in rejected(smuggle_secret)

    def unsorted_prefixes(document: dict) -> None:
        row = next(r for r in document["webhook_subscriptions"] if r["name"] == "ERP hook")
        row["event_prefixes"] = "lot,invoice"

    assert "sorted" in rejected(unsorted_prefixes)

    def credential_url(document: dict) -> None:
        document["webhook_subscriptions"][0]["url"] = "https://user:pass@erp.example.com/h"

    assert "credentials" in rejected(credential_url)

    def bad_fingerprint(document: dict) -> None:
        document["webhook_subscriptions"][0]["secret_prefix"] = "not-a-prefix"

    assert "fingerprint" in rejected(bad_fingerprint)


def test_snapshot_ops11_delivery_guards(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)

    def missing_subscription(document: dict) -> None:
        document["webhook_deliveries"][0]["subscription_name"] = "Ghost hook"

    assert "webhook subscription" in _rejected_fresh(snapshot, missing_subscription)

    def non_canonical_payload(document: dict) -> None:
        row = document["webhook_deliveries"][0]
        row["payload"] = row["payload"].replace('":', '": ', 1)

    assert "canonical" in _rejected_fresh(snapshot, non_canonical_payload)

    def payload_type_mismatch(document: dict) -> None:
        document["webhook_deliveries"][0]["event_type"] = "invoice.voided"

    assert "disagrees" in _rejected_fresh(snapshot, payload_type_mismatch)

    def attempt_gap(document: dict) -> None:
        row = next(
            r
            for r in document["webhook_delivery_attempts"]
            if r["delivery_event_type"] == "lot.moved" and r["attempt_no"] == 2
        )
        row["attempt_no"] = 3

    assert "contiguous" in _rejected_fresh(snapshot, attempt_gap)

    def count_exceeds_log(document: dict) -> None:
        row = next(r for r in document["webhook_deliveries"] if r["event_type"] == "lot.moved")
        row["attempt_count"] = 3

    assert "exceeds the attempt log" in _rejected_fresh(snapshot, count_exceeds_log)

    def attempts_omitted(document: dict) -> None:
        document["webhook_delivery_attempts"] = [
            r
            for r in document["webhook_delivery_attempts"]
            if r["delivery_event_type"] != "invoice.issued"
        ]
        document["counts"]["webhook_delivery_attempts"] = len(document["webhook_delivery_attempts"])

    assert "attempt" in _rejected_fresh(snapshot, attempts_omitted)


def test_snapshot_ops11_terminal_and_requeue(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)

    def reopen_delivered(document: dict) -> None:
        row = next(r for r in document["webhook_deliveries"] if r["event_type"] == "invoice.issued")
        row["status"] = "pending"
        row["attempt_count"] = 0
        row["delivered_at"] = ""
        row["last_attempt_at"] = ""
        row["last_status_code"] = None

    assert "delivered" in _rejected(conn, snapshot, reopen_delivered)

    def extra_attempt_on_delivered(document: dict) -> None:
        row = next(
            r
            for r in document["webhook_delivery_attempts"]
            if r["delivery_event_type"] == "invoice.issued"
        )
        extra = dict(row)
        extra["attempt_no"] = 2
        extra["attempted_at"] = "2026-12-20T10:02:00Z"
        document["webhook_delivery_attempts"].append(extra)
        document["counts"]["webhook_delivery_attempts"] += 1

    assert "terminal" in _rejected(conn, snapshot, extra_attempt_on_delivered)

    # A failed delivery requeued in the snapshot reconciles.
    document = copy.deepcopy(snapshot)
    row = next(r for r in document["webhook_deliveries"] if r["event_type"] == "invoice.voided")
    row["status"] = "pending"
    row["attempt_count"] = 0
    row["last_error"] = ""
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    stored = conn.execute(
        "SELECT status, attempt_count FROM webhook_deliveries WHERE event_type = 'invoice.voided'"
    ).fetchone()
    assert tuple(stored) == ("pending", 0)


def test_snapshot_ops11_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "webhook_delivery_attempts",
        "webhook_deliveries",
        "webhook_subscriptions",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="webhook_subscriptions"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="webhook_subscriptions"):
        transfer.export_csv(conn, "webhook_subscriptions")


def test_ops11_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops11(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "webhook_incoherent" not in names
    assert "webhook_secret_not_restored" not in names
    assert "webhook_delivery_failed" in names
    assert "webhook_delivery_stale_pending" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["webhooks_alerts"]["status"] == "degraded"
    assert checks["webhooks_alerts"]["secret_not_restored"] == 0
    assert checks["webhooks_alerts"]["failed_deliveries"] == 1
    assert checks["webhooks_alerts"]["stale_pending_deliveries"] == 1

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
        assert "secret_hash" not in text
        assert SECRET not in text
    subscriptions_csv = transfer.export_csv(conn, "webhook_subscriptions")
    assert "ERP hook,https://erp.example.com/hooks" in subscriptions_csv
    assert hash_secret(SECRET)[:12] in subscriptions_csv

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE webhook_deliveries SET attempt_count = 99
            WHERE event_type = 'lot.moved';
        UPDATE webhook_subscriptions SET secret_prefix = '000000000000'
            WHERE name = 'Audit sink';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "webhook_incoherent" in names
