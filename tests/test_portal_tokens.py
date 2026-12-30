"""Service tests for customer portal access tokens."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import timedelta

import pytest

from frostline import portal_tokens
from frostline.errors import (
    DatabaseError,
    NotFoundError,
    StateError,
    ValidationError,
)
from frostline.portal_tokens_schema import apply_portal_tokens_schema
from frostline.timeutil import format_ts, now_ts, parse_ts
from helpers import seed_customer


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_portal_tokens_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    yield conn


def issue(conn: sqlite3.Connection, **kwargs: object) -> dict[str, object]:
    # The daily cap is stated by the issuing admin; tests state 25
    # unless a case names its own limit.
    defaults: dict[str, object] = {"label": "AP system", "actor": "ops", "daily_limit": 25}
    defaults.update(kwargs)
    return portal_tokens.create_token(conn, "ACME", **defaults)  # type: ignore[arg-type]


def test_missing_schema_is_typed_error(conn: sqlite3.Connection) -> None:
    for table in ("portal_token_usage", "portal_access_log", "portal_tokens"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    seed_customer(conn, "ACME")
    with pytest.raises(DatabaseError, match="portal token tables are missing"):
        portal_tokens.create_token(conn, "ACME", daily_limit=25)
    apply_portal_tokens_schema(conn)
    apply_portal_tokens_schema(conn)  # second apply is a no-op
    conn.execute("DROP TABLE portal_access_log")
    with pytest.raises(DatabaseError, match="partially present"):
        apply_portal_tokens_schema(conn)


def test_create_shows_token_once_and_stores_only_hash(
    tconn: sqlite3.Connection,
) -> None:
    created = issue(tconn, scopes=("invoices", "statements"), valid_days=90)
    token = str(created["token"])
    assert token.startswith("flp_")
    assert created["scopes"] == ["invoices", "statements"]
    assert created["status"] == "active"
    assert created["expired"] is False
    assert created["token_prefix"] == token[:12]
    row = tconn.execute("SELECT * FROM portal_tokens").fetchone()
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in str(dict(row))
    fetched = portal_tokens.get_token(tconn, int(created["id"]))  # type: ignore[arg-type]
    assert "token" not in fetched
    assert "token_hash" not in fetched
    listed = portal_tokens.list_tokens(tconn, customer_code="acme")
    assert [entry["id"] for entry in listed] == [created["id"]]
    audit = tconn.execute("SELECT action FROM audit_log WHERE entity = 'portal_token'").fetchall()
    assert [entry["action"] for entry in audit] == ["portal_token.created"]


def test_create_validation(tconn: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError, match="customer"):
        portal_tokens.create_token(tconn, "NOPE", daily_limit=25)
    with pytest.raises(ValidationError, match="at least one scope"):
        issue(tconn, scopes=())
    with pytest.raises(ValidationError, match="scope must be one of"):
        issue(tconn, scopes=("everything",))
    with pytest.raises(ValidationError, match="scopes must be a list"):
        issue(tconn, scopes="statements")
    with pytest.raises(ValidationError, match="daily_limit must be between"):
        issue(tconn, daily_limit=0)
    with pytest.raises(ValidationError, match="daily_limit must be a whole number"):
        issue(tconn, daily_limit=True)
    with pytest.raises(ValidationError, match="either expires_at or valid_days"):
        issue(tconn, expires_at="2999-01-01T00:00:00Z", valid_days=30)
    with pytest.raises(ValidationError, match="born expired"):
        issue(tconn, expires_at="2000-01-01T00:00:00Z")
    with pytest.raises(ValidationError, match="expires_at must be"):
        issue(tconn, expires_at="")
    seed_customer(tconn, "GONE", status="closed")
    with pytest.raises(StateError, match="is closed"):
        portal_tokens.create_token(tconn, "GONE", daily_limit=25)


def test_verify_grants_and_spends_allowance(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, scopes=("statements",), daily_limit=2)
    token = str(created["token"])
    first = portal_tokens.verify_token(tconn, token, scope="statements", resource="PACK-2026-0001")
    assert first["ok"] is True
    assert first["customer_code"] == "ACME"
    assert first["used_today"] == 1
    assert first["remaining_today"] == 1
    second = portal_tokens.verify_token(tconn, token, scope="statements")
    assert second["remaining_today"] == 0
    third = portal_tokens.verify_token(tconn, token, scope="statements")
    assert third == {**third, "ok": False, "reason": "rate_limited"}
    fetched = portal_tokens.get_token(tconn, int(created["id"]))  # type: ignore[arg-type]
    assert fetched["last_used_at"] != ""
    log = portal_tokens.access_log(tconn, token_id=int(created["id"]))  # type: ignore[arg-type]
    assert [entry["outcome"] for entry in log] == ["denied", "granted", "granted"]
    assert log[-1]["resource"] == "PACK-2026-0001"
    assert log[0]["reason"] == "rate_limited"


def test_verify_denials(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, scopes=("statements",))
    token = str(created["token"])
    unknown = portal_tokens.verify_token(tconn, "flp_not-a-real-token", scope="sla")
    assert unknown == {"ok": False, "reason": "unknown_token", "scope": "sla"}
    wrong_scope = portal_tokens.verify_token(tconn, token, scope="invoices")
    assert wrong_scope["reason"] == "scope_not_granted"
    assert wrong_scope["used_today"] == 0  # denials spend nothing
    portal_tokens.revoke_token(
        tconn,
        int(created["id"]),
        reason="staff change",
        actor="ops",  # type: ignore[arg-type]
    )
    revoked = portal_tokens.verify_token(tconn, token, scope="statements")
    assert revoked["reason"] == "revoked"
    denied = portal_tokens.access_log(tconn, outcome="denied")
    assert [entry["reason"] for entry in denied] == [
        "revoked",
        "scope_not_granted",
        "unknown_token",
    ]
    assert denied[-1]["token_id"] is None
    assert denied[-1]["customer_code"] == ""


def test_verify_expiry_and_closed_customer(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, valid_days=1)
    token = str(created["token"])
    after_expiry = (parse_ts(str(created["expires_at"])) + timedelta(seconds=1)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    expired = portal_tokens.verify_token(tconn, token, scope="sla", at=after_expiry)
    assert expired["reason"] == "expired"
    at_expiry = portal_tokens.verify_token(tconn, token, scope="sla", at=str(created["expires_at"]))
    assert at_expiry["reason"] == "expired"  # expiry moment itself is out
    live = issue(tconn)
    tconn.execute("UPDATE customers SET status = 'closed' WHERE code = 'ACME'")
    tconn.commit()
    closed = portal_tokens.verify_token(tconn, str(live["token"]), scope="sla")
    assert closed["reason"] == "customer_closed"


def test_verify_argument_validation(tconn: sqlite3.Connection) -> None:
    created = issue(tconn)
    token = str(created["token"])
    with pytest.raises(ValidationError, match="token must be"):
        portal_tokens.verify_token(tconn, "  ", scope="sla")
    with pytest.raises(ValidationError, match="scope must be one of"):
        portal_tokens.verify_token(tconn, token, scope="everything")
    with pytest.raises(ValidationError, match="at must be"):
        portal_tokens.verify_token(tconn, token, scope="sla", at="")
    with pytest.raises(ValidationError, match="timezone"):
        portal_tokens.verify_token(tconn, token, scope="sla", at="2026-12-26T10:00:00")
    assert portal_tokens.access_log(tconn) == []  # nothing was judged


def test_revoke_is_idempotent_and_audited(tconn: sqlite3.Connection) -> None:
    created = issue(tconn)
    token_id = int(created["id"])  # type: ignore[arg-type]
    revoked = portal_tokens.revoke_token(tconn, token_id, reason="leaked in email", actor="ops")
    assert revoked["status"] == "revoked"
    assert revoked["revoked_by"] == "ops"
    assert revoked["revoke_reason"] == "leaked in email"
    again = portal_tokens.revoke_token(tconn, token_id, reason="again")
    assert again["revoke_reason"] == "leaked in email"  # first stamp stands
    actions = [
        row["action"]
        for row in tconn.execute(
            "SELECT action FROM audit_log WHERE entity = 'portal_token' ORDER BY id"
        )
    ]
    assert actions == ["portal_token.created", "portal_token.revoked"]
    with pytest.raises(NotFoundError, match="portal token"):
        portal_tokens.revoke_token(tconn, 9999)
    with pytest.raises(ValidationError, match="token id must be"):
        portal_tokens.get_token(tconn, True)  # type: ignore[arg-type]


def test_usage_and_expiring_reports(tconn: sqlite3.Connection) -> None:
    soon = issue(tconn, label="soon", valid_days=5, daily_limit=10)
    never = portal_tokens.create_token(tconn, "BETA", label="never", daily_limit=25)
    portal_tokens.verify_token(tconn, str(soon["token"]), scope="sla")
    portal_tokens.verify_token(tconn, str(soon["token"]), scope="sla")
    report = portal_tokens.usage_report(tconn)
    assert report["date"] == now_ts()[:10]
    assert report["total_used"] == 2
    by_label = {entry["label"]: entry for entry in report["tokens"]}
    assert by_label["soon"]["used"] == 2
    assert by_label["soon"]["remaining"] == 8
    assert by_label["never"]["used"] == 0
    only_acme = portal_tokens.usage_report(tconn, customer_code="ACME")
    assert [entry["label"] for entry in only_acme["tokens"]] == ["soon"]
    yesterday = portal_tokens.usage_report(tconn, on_date="2000-01-01")
    assert yesterday["total_used"] == 0
    expiring = portal_tokens.expiring_tokens(tconn, within_days=30)
    assert expiring["expiring_count"] == 1
    assert expiring["expired_count"] == 0
    assert expiring["tokens"][0]["label"] == "soon"
    assert portal_tokens.expiring_tokens(tconn, within_days=0)["tokens"] == []
    with pytest.raises(ValidationError, match="within_days must be between"):
        portal_tokens.expiring_tokens(tconn, within_days=-1)
    assert never["expires_at"] == ""


def test_rate_limit_resets_next_day(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, daily_limit=1)
    token = str(created["token"])
    # Creation stamps real now and takes no clock, so anchor the
    # day boundary after it instead of on a fixed calendar date.
    boundary = (parse_ts(now_ts()) + timedelta(days=1)).replace(
        hour=23, minute=59, second=0, microsecond=0
    )
    day_one = format_ts(boundary)
    assert portal_tokens.verify_token(tconn, token, scope="sla", at=day_one)["ok"]
    assert (
        portal_tokens.verify_token(tconn, token, scope="sla", at=day_one)["reason"]
        == "rate_limited"
    )
    day_two = portal_tokens.verify_token(
        tconn, token, scope="sla", at=format_ts(boundary + timedelta(minutes=2))
    )
    assert day_two["ok"] is True
    assert day_two["used_today"] == 1
