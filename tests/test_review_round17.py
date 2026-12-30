"""Adversarial review round 17: portal tokens, billing completeness,
error tracking. Defects proven failing-first, then fixed in the
owning modules; race guards pin behaviour that was already sound.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from frostline import (
    billing,
    billing_extras,
    billing_invoices,
    currency,
    error_tracking,
    portal_tokens,
    tax,
)
from frostline import db as db_module
from frostline.billing_completeness_schema import apply_billing_completeness_schema
from frostline.currency_schema import apply_currency_schema
from frostline.errors import StateError, ValidationError
from frostline.portal_tokens_schema import apply_portal_tokens_schema
from frostline.tax_schema import apply_tax_schema
from frostline.timeutil import parse_ts
from helpers import seed_customer

NOW = "2026-01-01T00:00:00Z"


# -- portal tokens ----------------------------------------------------


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_portal_tokens_schema(conn)
    seed_customer(conn, "ACME")
    yield conn


def test_verify_before_token_creation_is_denied(tconn: sqlite3.Connection) -> None:
    created = portal_tokens.create_token(tconn, "ACME", scopes=("sla",), daily_limit=5)
    before = (parse_ts(str(created["created_at"])) - timedelta(days=30)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    result = portal_tokens.verify_token(tconn, str(created["token"]), scope="sla", at=before)
    assert result["ok"] is False
    assert result["reason"] == "not_yet_valid"
    fetched = portal_tokens.get_token(tconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["last_used_at"] == ""  # a backdated attempt stamps nothing


def test_backdated_verify_cannot_rewind_last_used(tconn: sqlite3.Connection) -> None:
    created = portal_tokens.create_token(tconn, "ACME", scopes=("sla",), daily_limit=25)
    token = str(created["token"])
    created_at = parse_ts(str(created["created_at"]))
    later = (created_at + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = (created_at + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert portal_tokens.verify_token(tconn, token, scope="sla", at=later)["ok"]
    assert portal_tokens.verify_token(tconn, token, scope="sla", at=earlier)["ok"]
    fetched = portal_tokens.get_token(tconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["last_used_at"] == later


def test_token_plaintext_never_lands_in_log_or_reason(tconn: sqlite3.Connection) -> None:
    created = portal_tokens.create_token(tconn, "ACME", scopes=("sla",), daily_limit=25)
    token = str(created["token"])
    portal_tokens.verify_token(tconn, token, scope="sla", resource=f"pack?token={token}")
    log = portal_tokens.access_log(tconn)
    assert token not in json.dumps(log)
    revoked = portal_tokens.revoke_token(
        tconn,
        int(created["id"]),
        reason=f"leaked: {token}",  # type: ignore[arg-type]
    )
    assert token not in json.dumps(revoked)


def test_label_cannot_carry_a_token_lookalike(tconn: sqlite3.Connection) -> None:
    created = portal_tokens.create_token(
        tconn, "ACME", label="copy of flp_abcdefghijklmnopqrstuvwx", daily_limit=25
    )
    assert "flp_abcdefghijklmnopqrstuvwx" not in json.dumps(created)


def test_oversized_token_presentation_is_typed(tconn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError, match="token"):
        portal_tokens.verify_token(tconn, "flp_" + "x" * 100_000, scope="sla")
    assert portal_tokens.access_log(tconn) == []


def test_double_verify_last_request_race_guard(tmp_path: Path) -> None:
    """Two connections, one allowance left: exactly one grant."""
    path = str(tmp_path / "race.db")
    setup = db_module.connect(path)
    apply_portal_tokens_schema(setup)
    seed_customer(setup, "ACME")
    created = portal_tokens.create_token(setup, "ACME", scopes=("sla",), daily_limit=1)
    token = str(created["token"])
    setup.close()
    results: list[dict[str, Any]] = []

    def attempt() -> None:
        conn = db_module.connect(path)
        try:
            results.append(portal_tokens.verify_token(conn, token, scope="sla"))
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(bool(entry["ok"]) for entry in results) == [False, True]
    assert [entry["reason"] for entry in results if not entry["ok"]] == ["rate_limited"]


# -- billing completeness ---------------------------------------------


def seed_activity(conn: sqlite3.Connection) -> None:
    customer_id = seed_customer(conn, "ACME", now=NOW)
    cursor = conn.execute(
        "INSERT INTO products (customer_id, sku, name, created_at) VALUES (?, 'PEAS', 'Peas', ?)",
        (customer_id, NOW),
    )
    product_id = int(cursor.lastrowid or 0)
    cursor = conn.execute(
        "INSERT INTO lots (product_id, lot_code, created_at) VALUES (?, 'L1', ?)",
        (product_id, NOW),
    )
    lot_id = int(cursor.lastrowid or 0)
    conn.execute(
        "INSERT INTO movements (kind, lot_id, qty_units, created_at) "
        "VALUES ('receive', ?, 100, '2026-01-01T08:00:00Z')",
        (lot_id,),
    )
    conn.commit()
    billing.create_rate_card(
        conn,
        name="Standard 2026",
        effective_from="2026-01-01",
        storage_cents_per_unit_day=10,
        receiving_cents_per_unit=50,
        picking_cents_per_unit=30,
        shipping_cents_per_order=500,
        min_charge_cents=0,
        tax_rate_bps=1000,
    )


def issued_invoice(conn: sqlite3.Connection) -> dict[str, Any]:
    seed_activity(conn)
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    return billing_invoices.issue_invoice(conn, invoice["number"], issued_at="2026-01-11T09:00:00Z")


def test_credit_note_hostile_issued_at_is_typed(conn: sqlite3.Connection) -> None:
    issued = issued_invoice(conn)
    for hostile in ("", 0, False, []):
        with pytest.raises(ValidationError):
            billing_extras.issue_credit_note(
                conn,
                issued["number"],
                reason="x",
                amount_cents=100,
                issued_at=hostile,  # type: ignore[arg-type]
            )
    assert billing_extras.list_credit_notes(conn, customer_code="ACME") == []


def test_credit_note_cannot_predate_its_invoice(conn: sqlite3.Connection) -> None:
    issued = issued_invoice(conn)
    with pytest.raises(ValidationError, match="before"):
        billing_extras.issue_credit_note(
            conn,
            issued["number"],
            reason="x",
            amount_cents=100,
            issued_at="2026-01-05T09:00:00Z",
        )


def test_credit_note_line_ids_are_strict_ints(conn: sqlite3.Connection) -> None:
    issued = issued_invoice(conn)
    line_id = int(
        conn.execute(
            "SELECT id FROM invoice_lines WHERE invoice_id = ? ORDER BY id LIMIT 1",
            (issued["id"],),
        ).fetchone()["id"]
    )
    for hostile in (True, float(line_id), str(line_id)):
        with pytest.raises(ValidationError):
            billing_extras.issue_credit_note(
                conn,
                issued["number"],
                reason="x",
                lines=[(hostile, 100)],  # type: ignore[list-item]
            )
    with pytest.raises(ValidationError):
        billing_extras.issue_credit_note(
            conn,
            issued["number"],
            reason="x",
            lines=[(line_id,)],  # type: ignore[list-item]
        )


def test_credit_note_partial_fx_snapshot_is_typed(conn: sqlite3.Connection) -> None:
    apply_currency_schema(conn)
    seed_activity(conn)
    currency.create_currency(conn, code="USD", name="US dollar", is_base=True)
    currency.create_currency(conn, code="EUR", name="Euro")
    currency.create_fx_rate(
        conn,
        from_code="EUR",
        to_code="USD",
        rate_numerator=108,
        rate_denominator=100,
        valid_from="2026-01-01",
        valid_to="2026-01-31",
        source="test",
    )
    card = billing.list_rate_cards(conn)[0]
    currency.assign_rate_card_currency(conn, rate_card_id=int(card["id"]), currency_code="EUR")
    invoice = billing_invoices.generate_invoice(
        conn, customer_code="ACME", period_start="2026-01-01", period_end="2026-01-10"
    )
    issued = billing_invoices.issue_invoice(
        conn, invoice["number"], issued_at="2026-01-11T09:00:00Z"
    )
    apply_billing_completeness_schema(conn)
    # A snapshot stamp with the rate parts missing must not crash raw.
    conn.execute(
        "UPDATE invoice_currencies SET fx_rate_numerator = NULL, fx_rate_denominator = NULL"
    )
    conn.commit()
    with pytest.raises(StateError, match="FX"):
        billing_extras.issue_credit_note(conn, issued["number"], reason="x", amount_cents=100)
    assert billing_extras.list_credit_notes(conn, customer_code="ACME") == []


def test_concurrent_credit_notes_cannot_overcredit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "credit.db")
    setup = db_module.connect(path)
    issued = issued_invoice(setup)
    total = int(issued["total_cents"])
    number = str(issued["number"])
    setup.close()

    # Force both issuers to read the already-credited total before
    # either writes, when the check runs outside the transaction.
    original = billing_extras._credited_against_invoice
    calls = 0
    lock = threading.Lock()
    both_read = threading.Event()

    def gated(conn: sqlite3.Connection, invoice_id: int) -> int:
        nonlocal calls
        value = original(conn, invoice_id)
        with lock:
            calls += 1
            if calls >= 2:
                both_read.set()
        both_read.wait(timeout=2)
        return value

    monkeypatch.setattr(billing_extras, "_credited_against_invoice", gated)
    outcomes: list[str] = []

    def attempt() -> None:
        conn = db_module.connect(path)
        try:
            billing_extras.issue_credit_note(conn, number, reason="race", amount_cents=total)
            outcomes.append("issued")
        except ValidationError:
            outcomes.append("refused")
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["issued", "refused"]


# -- tax shortfall ------------------------------------------------------


def test_tax_rule_hostile_valid_to_is_typed(conn: sqlite3.Connection) -> None:
    apply_tax_schema(conn)
    seed_customer(conn, "ACME")
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario")
    for hostile in (0, False, [], None):
        with pytest.raises(ValidationError):
            tax.create_rule(
                conn,
                jurisdiction_code="CA-ON",
                charge_kind="shortfall",
                rate_bps=500,
                valid_from="2026-01-01",
                valid_to=hostile,  # type: ignore[arg-type]
            )


def test_compute_tax_unknown_kind_is_typed(conn: sqlite3.Connection) -> None:
    apply_tax_schema(conn)
    customer_id = seed_customer(conn, "ACME")
    tax.create_jurisdiction(conn, code="CA-ON", name="Ontario")
    tax.set_profile(conn, customer_code="ACME", jurisdiction_code="CA-ON")
    with pytest.raises(ValidationError, match="charge kind"):
        tax.compute_tax(
            conn,
            customer_id=customer_id,
            lines=[{"kind": "bogus", "amount_cents": 1000}],
            on_date=date(2026, 1, 31),
            fallback_bps=1000,
        )
    # Case is canonicalised, as with every other choice field.
    computed = tax.compute_tax(
        conn,
        customer_id=customer_id,
        lines=[{"kind": "SHORTFALL", "amount_cents": 1000}],
        on_date=date(2026, 1, 31),
        fallback_bps=1000,
    )
    assert computed is not None
    assert computed["breakdown"][0]["charge_kind"] == "shortfall"


def test_persist_breakdown_bogus_source_is_typed(conn: sqlite3.Connection) -> None:
    apply_tax_schema(conn)
    issued = issued_invoice(conn)
    with pytest.raises(ValidationError, match="tax source"):
        tax.persist_breakdown(
            conn,
            int(issued["id"]),
            [
                {
                    "jurisdiction_code": "CA-ON",
                    "charge_kind": "shortfall",
                    "taxable_cents": 1000,
                    "rate_bps": 500,
                    "tax_cents": 50,
                    "source": "made_up",
                    "reason": "",
                }
            ],
        )


# -- error tracking -----------------------------------------------------


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> None:
        self.calls.append((url, body, dict(headers), timeout))


DSN = "https://publickey123@o42.ingest.example.invalid/4507"
URL = "https://errors.example.invalid/hook"


def test_sentry_envelope_length_survives_key_scrub() -> None:
    transport = FakeTransport()
    assert error_tracking.report_error(
        ValidationError("failed with key publickey123 in text"),
        environ={"FROSTLINE_SENTRY_DSN": DSN},
        transport=transport,
    )
    _head, item, payload = transport.calls[0][1].decode("utf-8").strip().split("\n")
    assert "publickey123" not in payload
    assert json.loads(item)["length"] == len(payload.encode("utf-8"))
    json.loads(payload)  # still valid JSON after scrubbing


def test_sentry_short_key_does_not_corrupt_envelope() -> None:
    transport = FakeTransport()
    assert error_tracking.report_error(
        ValidationError("banana"),
        environ={"FROSTLINE_SENTRY_DSN": "https://a@o42.example.invalid/7"},
        transport=transport,
    )
    _head, item, payload = transport.calls[0][1].decode("utf-8").strip().split("\n")
    event = json.loads(payload)
    assert json.loads(item)["length"] == len(payload.encode("utf-8"))
    assert event["exception"]["values"][0]["value"] == "banana"


@pytest.mark.parametrize(
    "dsn",
    [
        "https://key@host.example.invalid/../7",  # path traversal prefix
        "https://key@host.example.invalid/%2e%2e/7",
        "https://key@host.example.invalid/prefix/../7",
        "https://key@host.example.invalid/\u0667",  # unicode digit project
        "https://key,evil@host.example.invalid/7",  # auth-header field injection
        "https://key%40evil@host.example.invalid/7",
    ],
)
def test_sentry_hostile_dsn_ignored(dsn: str) -> None:
    transport = FakeTransport()
    assert not error_tracking.report_error(
        ValidationError("boom"), environ={"FROSTLINE_SENTRY_DSN": dsn}, transport=transport
    )
    assert transport.calls == []


def test_configured_secret_as_context_key_is_scrubbed() -> None:
    transport = FakeTransport()
    assert error_tracking.report_error(
        ValidationError("boom"),
        context={"hook-secret": "x", "nested": {"hook-secret": "y"}},
        environ={
            "FROSTLINE_ERROR_WEBHOOK_URL": URL,
            "FROSTLINE_ERROR_WEBHOOK_TOKEN": "hook-secret",
        },
        transport=transport,
    )
    assert b"hook-secret" not in transport.calls[0][1]


def test_context_huge_int_and_bytes_do_not_break_or_leak() -> None:
    transport = FakeTransport()
    assert error_tracking.report_error(
        ValidationError("boom"),
        context={"count": 10**5000, "blob": b"raw-secret-bytes"},
        environ={"FROSTLINE_ERROR_WEBHOOK_URL": URL},
        transport=transport,
    )
    body = transport.calls[0][1]
    assert b"raw-secret-bytes" not in body
    payload = json.loads(body)
    assert len(str(payload["context"]["count"])) <= 32


def test_webhook_token_prefix_not_leaked_by_truncation() -> None:
    transport = FakeTransport()
    token = "hook-secret-token-value"
    message = "x" * 495 + token
    assert error_tracking.report_error(
        ValidationError(message),
        environ={
            "FROSTLINE_ERROR_WEBHOOK_URL": URL,
            "FROSTLINE_ERROR_WEBHOOK_TOKEN": token,
        },
        transport=transport,
    )
    body = transport.calls[0][1].decode("utf-8")
    assert token[:5] not in body


def test_webhook_url_with_backslash_is_ignored() -> None:
    transport = FakeTransport()
    env = {"FROSTLINE_ERROR_WEBHOOK_URL": "https://example.invalid\\@evil.example.invalid/hook"}
    assert not error_tracking.report_error(
        ValidationError("boom"), environ=env, transport=transport
    )
    assert transport.calls == []
