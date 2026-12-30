"""Snapshot v15 completeness: portal tokens, credit-note FX."""

from __future__ import annotations

import copy
import sqlite3
from datetime import datetime, timezone

import pytest

from frostline import backup as backup_module
from frostline import db as db_module
from frostline import interchange, observability, portal_tokens, transfer
from frostline.errors import ValidationError
from helpers import seed_customer

UTC = timezone.utc

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

# Customers, currencies, the invoice, and the credit note are
# parents: customers and currencies are earlier snapshot
# entities, the note links only because it already exists.
PARENTS = """
INSERT INTO customers (id, code, name, billing_terms_days,
    credit_limit_cents, status, created_at) VALUES
    (1, 'ACME', 'Acme Foods', 30, 0, 'active',
     '2026-01-01T00:00:00Z'),
    (2, 'BETA', 'Beta Retail', 30, 0, 'active',
     '2026-01-01T00:00:00Z');
INSERT INTO currencies (id, code, name, minor_units, is_base,
    status, note, created_at, retired_at) VALUES
    (1, 'USD', 'US dollar', 2, 1, 'active', '',
     '2026-01-01T00:00:00Z', ''),
    (2, 'EUR', 'Euro', 2, 0, 'active', '',
     '2026-01-01T00:00:00Z', '');
INSERT INTO invoices (id, customer_id, number, status,
    subtotal_cents, tax_cents, total_cents, created_at) VALUES
    (1, 1, 'INV-2026-0001', 'issued', 10000, 0, 10000,
     '2026-12-01T00:00:00Z');
INSERT INTO credit_notes (id, customer_id, invoice_id, number,
    status, amount_cents, reason, issued_at, created_at) VALUES
    (1, 1, 1, 'CN-2026-0001', 'open', 5000, 'damaged cases',
     '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z');
"""

ENTITIES = (
    "portal_tokens",
    "portal_access_log",
    "portal_token_usage",
    "credit_note_currencies",
)


def seed_ops10(conn: sqlite3.Connection) -> None:
    conn.executescript(PARENTS)
    conn.executescript(
        """
        INSERT INTO portal_tokens (id, customer_id, label,
            token_prefix, token_hash, scopes, status, daily_limit,
            expires_at, last_used_at, created_at, created_by,
            revoked_at, revoked_by, revoke_reason) VALUES
            (1, 1, 'AP system', 'flp_AbCd1234',
             printf('%064d', 1), 'invoices,statements', 'active',
             100, '2027-06-01T00:00:00Z',
             '2026-12-26T10:00:00Z', '2026-12-01T09:00:00Z',
             'ops', '', '', ''),
            (2, 1, 'old integration', 'flp_XyZ98765',
             printf('%064d', 2), 'sla', 'revoked', 1000, '', '',
             '2026-11-01T09:00:00Z', 'ops',
             '2026-12-20T09:00:00Z', 'lee', 'rotated'),
            (3, 2, 'statements feed', 'flp_QwErTy12',
             printf('%064d', 3), 'statements', 'active', 50,
             '2027-01-10T00:00:00Z', '',
             '2026-12-10T09:00:00Z', 'ops', '', '', ''),
            (4, 1, 'seasonal', 'flp_ZxCvBn34',
             printf('%064d', 4), 'invoices', 'active', 10,
             '2026-12-20T00:00:00Z', '',
             '2026-11-15T09:00:00Z', 'ops', '', '', '');
        INSERT INTO portal_access_log (id, token_id, customer_id,
            scope, resource, outcome, reason, accessed_at) VALUES
            (1, 1, 1, 'statements', 'PACK-2026-0001', 'granted',
             '', '2026-12-25T10:00:00Z'),
            (2, 1, 1, 'invoices', 'INV-2026-0001', 'granted',
             '', '2026-12-26T10:00:00Z'),
            (3, 1, 1, 'invoices', 'INV-2026-0001', 'granted',
             '', '2026-12-26T10:00:00Z'),
            (4, 1, 1, 'sla', '', 'denied', 'scope_not_granted',
             '2026-12-26T10:05:00Z'),
            (5, NULL, NULL, 'statements', '', 'denied',
             'unknown_token', '2026-12-26T11:00:00Z'),
            (6, NULL, NULL, 'statements', '', 'denied',
             'unknown_token', '2026-12-26T11:00:00Z'),
            (7, 2, 1, 'sla', '', 'denied', 'revoked',
             '2026-12-21T09:00:00Z');
        INSERT INTO portal_token_usage (token_id, usage_date,
            request_count) VALUES
            (1, '2026-12-25', 1),
            (1, '2026-12-26', 2);
        INSERT INTO credit_note_currencies (credit_note_id,
            currency_code, base_currency_code, fx_rate_numerator,
            fx_rate_denominator, amount_base_cents,
            snapshotted_at) VALUES
            (1, 'EUR', 'USD', 27, 25, 5400,
             '2026-12-05T00:00:00Z');
        """
    )
    conn.commit()


def entities(snapshot: dict) -> dict:
    return {entity: snapshot[entity] for entity in interchange.SNAPSHOT_ENTITIES}


def fresh_with_parents() -> sqlite3.Connection:
    fresh = db_module.connect(":memory:")
    fresh.executescript(PARENTS)
    fresh.commit()
    return fresh


def test_snapshot_v15_round_trip_ops10(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    snapshot = interchange.export_snapshot(conn)
    assert snapshot["schema_version"] == 44
    for entity, count in (
        ("portal_tokens", 4),
        ("portal_access_log", 7),
        ("portal_token_usage", 2),
        ("credit_note_currencies", 1),
    ):
        assert snapshot["counts"][entity] == count, entity
    # Credential material never leaves in a snapshot.
    document = str(snapshot)
    assert "token_hash" not in document
    for digit in "1234":
        assert digit.zfill(64) not in document
    token = next(r for r in snapshot["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")
    assert token["customer_code"] == "ACME"
    assert token["scopes"] == "invoices,statements"
    credit = snapshot["credit_note_currencies"][0]
    assert credit["credit_note_number"] == "CN-2026-0001"
    assert credit["amount_base_cents"] == 5400

    fresh = fresh_with_parents()
    try:
        summary = interchange.import_snapshot(fresh, snapshot, actor="sam")
        assert summary["applied"] is True, summary["errors"]
        assert summary["counts"]["portal_tokens"]["created"] == 4
        assert summary["counts"]["portal_access_log"]["created"] == 7
        assert summary["counts"]["portal_token_usage"]["created"] == 2
        assert summary["counts"]["credit_note_currencies"]["created"] == 1
        assert entities(interchange.export_snapshot(fresh)) == entities(snapshot)

        # Restored tokens carry the unusable marker, revoked
        # state included, never a credential.
        hashes = {
            row[0]: row[1]
            for row in fresh.execute("SELECT token_prefix, token_hash FROM portal_tokens")
        }
        assert all(value.startswith("snapshot-restored-") for value in hashes.values())
        assert all(len(value) == 64 for value in hashes.values())
        report = backup_module.doctor(fresh, now=NOW)
        names = {finding["check"] for finding in report["findings"]}
        assert "portal_token_credential_not_restored" in names
        assert "portal_token_incoherent" not in names

        converged = interchange.import_snapshot(fresh, snapshot, on_conflict="update")
        assert converged["applied"] is True, converged["errors"]
        assert converged["counts"]["portal_tokens"]["updated"] == 4
        assert converged["counts"]["portal_access_log"]["updated"] == 7
        assert converged["counts"]["portal_token_usage"]["updated"] == 2

        skipped = interchange.import_snapshot(fresh, snapshot, on_conflict="skip")
        assert skipped["applied"] is True, skipped["errors"]
        assert skipped["counts"]["portal_tokens"]["skipped"] == 4
        assert skipped["counts"]["portal_access_log"]["skipped"] == 7
    finally:
        fresh.close()


def test_restored_token_cannot_verify_and_live_hash_survives(
    conn: sqlite3.Connection,
) -> None:
    seed_customer(conn, "ACME")
    created = portal_tokens.create_token(
        conn, "ACME", label="AP system", actor="ops", daily_limit=25
    )
    plaintext = str(created["token"])
    assert portal_tokens.verify_token(conn, plaintext, scope="invoices")["ok"] is True
    snapshot = interchange.export_snapshot(conn)
    assert plaintext not in str(snapshot)

    fresh = db_module.connect(":memory:")
    try:
        seed_customer(fresh, "ACME")
        summary = interchange.import_snapshot(fresh, snapshot)
        assert summary["applied"] is True, summary["errors"]
        # The record restored; the credential did not.
        denied = portal_tokens.verify_token(fresh, plaintext, scope="invoices")
        assert denied == {"ok": False, "reason": "unknown_token", "scope": "invoices"}
        listed = portal_tokens.list_tokens(fresh)
        assert len(listed) == 1
        assert listed[0]["status"] == "active"
        assert listed[0]["token_prefix"] == created["token_prefix"]
    finally:
        fresh.close()

    # Reconciling the snapshot against the live database under
    # update must not overwrite the working credential.
    summary = interchange.import_snapshot(conn, snapshot, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    assert portal_tokens.verify_token(conn, plaintext, scope="invoices")["ok"] is True


def test_snapshot_v14_document_still_imports(conn: sqlite3.Connection) -> None:
    document = {
        "format": "frostline-snapshot",
        "schema_version": 14,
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
    fresh = fresh_with_parents()
    try:
        summary = interchange.import_snapshot(fresh, document)
        assert summary["applied"] is False
        return " ".join(error["error"] for error in summary["errors"])
    finally:
        fresh.close()


def test_snapshot_ops10_token_guards(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    snapshot = interchange.export_snapshot(conn)

    def rejected(mutate) -> str:  # type: ignore[no-untyped-def]
        return _rejected(conn, snapshot, mutate)

    def smuggle_hash(document: dict) -> None:
        next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")[
            "token_hash"
        ] = "a" * 64

    assert "credential material" in rejected(smuggle_hash)

    def smuggle_plaintext(document: dict) -> None:
        next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")[
            "label"
        ] = "key flp_AbCd1234EfGh5678"

    assert "credential material" in rejected(smuggle_plaintext)

    def revive_revoked(document: dict) -> None:
        row = next(r for r in document["portal_tokens"] if r["status"] == "revoked")
        row["status"] = "active"
        row["revoked_at"] = ""
        row["revoked_by"] = ""
        row["revoke_reason"] = ""

    assert "revoked" in rejected(revive_revoked)

    def unsorted_scopes(document: dict) -> None:
        next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")[
            "scopes"
        ] = "statements,invoices"

    assert "sorted" in rejected(unsorted_scopes)

    def unknown_scope(document: dict) -> None:
        next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")[
            "scopes"
        ] = "admin"

    assert "subset" in rejected(unknown_scope)

    def born_expired(document: dict) -> None:
        next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")[
            "expires_at"
        ] = "2026-12-01T09:00:00Z"

    assert "born expired" in rejected(born_expired)

    def log_for_missing_token(document: dict) -> None:
        document["portal_access_log"][0]["token_prefix"] = "flp_ZZZZ9999"

    assert "portal token" in _rejected_fresh(snapshot, log_for_missing_token)

    def usage_for_missing_token(document: dict) -> None:
        document["portal_token_usage"][0]["token_created_at"] = "2026-01-01T00:00:00Z"

    assert "portal token" in _rejected_fresh(snapshot, usage_for_missing_token)

    def granted_with_reason(document: dict) -> None:
        row = next(r for r in document["portal_access_log"] if r["outcome"] == "granted")
        row["reason"] = "revoked"

    assert "no denial reason" in rejected(granted_with_reason)


def test_snapshot_ops10_revocation_propagates(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    snapshot = interchange.export_snapshot(conn)
    document = copy.deepcopy(snapshot)
    row = next(r for r in document["portal_tokens"] if r["token_prefix"] == "flp_AbCd1234")
    row["status"] = "revoked"
    row["revoked_at"] = "2026-12-26T12:30:00Z"
    row["revoked_by"] = "lee"
    row["revoke_reason"] = "compromised"
    summary = interchange.import_snapshot(conn, document, on_conflict="update")
    assert summary["applied"] is True, summary["errors"]
    stored = conn.execute(
        "SELECT status, token_hash FROM portal_tokens WHERE token_prefix = 'flp_AbCd1234'"
    ).fetchone()
    assert stored[0] == "revoked"
    assert stored[1] == "1".zfill(64)


def test_snapshot_ops10_credit_guards(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    snapshot = interchange.export_snapshot(conn)

    def wrong_base(document: dict) -> None:
        document["credit_note_currencies"][0]["amount_base_cents"] = 5401

    assert "exact conversion" in _rejected_fresh(snapshot, wrong_base)

    def rewrite_history(document: dict) -> None:
        document["credit_note_currencies"][0]["snapshotted_at"] = "2026-12-06T00:00:00Z"

    assert "recorded history" in _rejected(conn, snapshot, rewrite_history)

    def missing_note(document: dict) -> None:
        document["credit_note_currencies"][0]["credit_note_number"] = "CN-2026-9999"

    assert "credit note" in _rejected_fresh(snapshot, missing_note)


def test_snapshot_ops10_missing_tables(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    snapshot = interchange.export_snapshot(conn)
    for table in (
        "portal_token_usage",
        "portal_access_log",
        "portal_tokens",
        "credit_note_currencies",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    exported = interchange.export_snapshot(conn)
    for entity in ENTITIES:
        assert exported[entity] == []
    with pytest.raises(ValidationError, match="portal_tokens"):
        interchange.import_snapshot(conn, snapshot)
    with pytest.raises(ValidationError, match="portal_tokens"):
        transfer.export_csv(conn, "portal_tokens")


def test_ops10_doctor_health_and_csv(conn: sqlite3.Connection) -> None:
    seed_ops10(conn)
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "portal_token_incoherent" not in names
    assert "credit_note_currency_incoherent" not in names
    assert "portal_token_credential_not_restored" not in names
    assert "portal_token_expired" in names
    assert "portal_token_expiring" in names
    health = observability.health_check(conn, db_path=":memory:", now=NOW)
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["portal_tokens_alerts"]["status"] == "degraded"
    assert checks["portal_tokens_alerts"]["expired_tokens"] == 1
    assert checks["portal_tokens_alerts"]["expiring_tokens"] == 1
    assert checks["portal_tokens_alerts"]["credential_not_restored"] == 0

    for entity in ENTITIES:
        text = transfer.export_csv(conn, entity)
        assert text.splitlines()[0]
        assert len(text.splitlines()) > 1
        assert "token_hash" not in text
    assert "ACME,AP system,flp_AbCd1234" in transfer.export_csv(conn, "portal_tokens")
    assert "CN-2026-0001,EUR,USD,27,25,5400" in transfer.export_csv(conn, "credit_note_currencies")

    # Corrupt the data the way hand edits could.
    conn.executescript(
        """
        UPDATE portal_token_usage SET request_count = 99
            WHERE usage_date = '2026-12-26';
        UPDATE credit_note_currencies SET currency_code = 'XXX';
        """
    )
    conn.commit()
    report = backup_module.doctor(conn, now=NOW)
    names = {finding["check"] for finding in report["findings"]}
    assert "portal_token_incoherent" in names
    assert "credit_note_currency_incoherent" in names
