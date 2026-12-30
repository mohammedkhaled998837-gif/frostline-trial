"""Deep boundary tests: portal tokens.

Round-18 companion to the service suites. Those pin the happy paths;
these pin the edges they leave open: numeric bounds at their exact
limits, denial precedence when several reasons apply at once, and
rate-limit day rollover across month/year/leap boundaries and UTC
offsets. Tax, FX, and error-tracking companions live in
test_deep_ops10_tax.py, test_deep_ops10_fx.py, and
test_deep_ops10_errors.py.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from frostline import portal_tokens
from frostline.errors import ValidationError
from frostline.portal_tokens_schema import apply_portal_tokens_schema
from frostline.timeutil import parse_ts
from helpers import seed_customer


@pytest.fixture()
def tconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_portal_tokens_schema(conn)
    seed_customer(conn, "ACME")
    seed_customer(conn, "BETA")
    yield conn


def issue(conn: sqlite3.Connection, customer: str = "ACME", **kwargs: Any) -> dict[str, Any]:
    # The issuing admin states the daily cap; tests state 25 unless
    # a case names its own limit.
    kwargs.setdefault("daily_limit", 25)
    return portal_tokens.create_token(conn, customer, **kwargs)


def test_create_numeric_bounds_at_exact_limits(tconn: sqlite3.Connection) -> None:
    one_day = issue(tconn, valid_days=1)
    created = parse_ts(str(one_day["created_at"]))
    assert parse_ts(str(one_day["expires_at"])) - created == timedelta(days=1)
    longest = issue(tconn, valid_days=3650, daily_limit=1_000_000)
    assert parse_ts(str(longest["expires_at"])) - parse_ts(str(longest["created_at"])) == timedelta(
        days=3650
    )
    assert longest["daily_limit"] == 1_000_000
    for kwargs in (
        {"valid_days": 0},
        {"valid_days": 3651},
        {"valid_days": True},
        {"valid_days": "30"},
        {"daily_limit": 1_000_001},
        {"daily_limit": 2.5},
    ):
        with pytest.raises(ValidationError):
            issue(tconn, **kwargs)
    # Refused creations leave nothing behind.
    assert len(portal_tokens.list_tokens(tconn)) == 2


def test_scopes_dedupe_sort_and_label_bounds(tconn: sqlite3.Connection) -> None:
    created = issue(
        tconn,
        scopes=["sla", "invoices", "sla", "statements", "invoices"],
        label="  padded label  ",
    )
    assert created["scopes"] == ["invoices", "sla", "statements"]
    assert created["label"] == "padded label"
    # Scope names are case-folded and trimmed to the canonical set.
    folded = issue(tconn, scopes=[" SLA ", "Invoices"])
    assert folded["scopes"] == ["invoices", "sla"]
    with pytest.raises(ValidationError, match="scope must be one of"):
        issue(tconn, scopes=["everything"])
    assert issue(tconn, label="x" * 120)["label"] == "x" * 120
    with pytest.raises(ValidationError, match="label must be at most 120"):
        issue(tconn, label="x" * 121)


def test_verify_second_before_expiry_and_suspended_customer(
    tconn: sqlite3.Connection,
) -> None:
    created = issue(tconn, valid_days=1)
    just_before = parse_ts(str(created["expires_at"])) - timedelta(seconds=1)
    moment = just_before.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert portal_tokens.verify_token(tconn, str(created["token"]), scope="sla", at=moment)["ok"]
    # Suspension is a billing state, not a portal cut-off: only
    # closure denies (documented behaviour, pinned here).
    tconn.execute("UPDATE customers SET status = 'suspended' WHERE code = 'ACME'")
    tconn.commit()
    live = issue(tconn)
    assert portal_tokens.verify_token(tconn, str(live["token"]), scope="sla")["ok"]


def test_denial_precedence_when_reasons_stack(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, scopes=("statements",), daily_limit=1, valid_days=1)
    token = str(created["token"])
    expiry = str(created["expires_at"])
    # Spend the day's only request, then ask out of scope: scope is
    # judged before the rate limit.
    assert portal_tokens.verify_token(tconn, token, scope="statements")["ok"]
    assert portal_tokens.verify_token(tconn, token, scope="invoices")["reason"] == (
        "scope_not_granted"
    )
    # Closed customer outranks scope.
    tconn.execute("UPDATE customers SET status = 'closed' WHERE code = 'ACME'")
    tconn.commit()
    assert portal_tokens.verify_token(tconn, token, scope="invoices")["reason"] == (
        "customer_closed"
    )
    # Expiry outranks closure.
    assert portal_tokens.verify_token(tconn, token, scope="invoices", at=expiry)["reason"] == (
        "expired"
    )
    # Revocation outranks everything.
    portal_tokens.revoke_token(tconn, int(created["id"]))
    assert portal_tokens.verify_token(tconn, token, scope="invoices", at=expiry)["reason"] == (
        "revoked"
    )


def test_verify_before_creation_is_not_yet_valid(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, daily_limit=1)
    token = str(created["token"])
    before = parse_ts(str(created["created_at"])) - timedelta(seconds=1)
    moment = before.strftime("%Y-%m-%dT%H:%M:%SZ")
    result = portal_tokens.verify_token(tconn, token, scope="sla", at=moment)
    assert result["ok"] is False and result["reason"] == "not_yet_valid"
    assert result["used_today"] == 0  # spends nothing
    at_creation = portal_tokens.verify_token(
        tconn, token, scope="sla", at=str(created["created_at"])
    )
    assert at_creation["ok"]


def test_token_presentation_trimmed_but_case_exact(tconn: sqlite3.Connection) -> None:
    created = issue(tconn)
    token = str(created["token"])
    assert portal_tokens.verify_token(tconn, f"  {token}\n", scope="sla")["ok"]
    flipped = token.swapcase()
    assert flipped != token
    assert portal_tokens.verify_token(tconn, flipped, scope="sla")["reason"] == "unknown_token"
    spaced = token[:8] + " " + token[8:]
    assert portal_tokens.verify_token(tconn, spaced, scope="sla")["reason"] == "unknown_token"


@pytest.mark.parametrize(
    ("day_one", "day_two"),
    [
        ("2027-01-31T23:59:59Z", "2027-02-01T00:00:00Z"),  # month rollover
        ("2027-12-31T23:59:59Z", "2028-01-01T00:00:00Z"),  # year rollover
        ("2028-02-29T23:59:59Z", "2028-03-01T00:00:00Z"),  # leap day
    ],
)
def test_rate_limit_rollover_boundaries(
    tconn: sqlite3.Connection, day_one: str, day_two: str
) -> None:
    created = issue(tconn, daily_limit=1)
    token = str(created["token"])
    assert portal_tokens.verify_token(tconn, token, scope="sla", at=day_one)["ok"]
    assert portal_tokens.verify_token(tconn, token, scope="sla", at=day_one)["reason"] == (
        "rate_limited"
    )
    rolled = portal_tokens.verify_token(tconn, token, scope="sla", at=day_two)
    assert rolled["ok"] and rolled["used_today"] == 1 and rolled["remaining_today"] == 0


def test_rate_limit_day_is_utc_not_local_offset(tconn: sqlite3.Connection) -> None:
    created = issue(tconn, daily_limit=1)
    token = str(created["token"])
    # A fixed calendar date would fall before the token's real
    # creation once that date passes, so anchor two days after it.
    local_day = parse_ts(str(created["created_at"])).date() + timedelta(days=2)
    utc_day = local_day + timedelta(days=1)
    # 23:30 at UTC-2 is already 01:30 UTC the next day; the
    # allowance spent is that UTC day's.
    granted = portal_tokens.verify_token(
        tconn, token, scope="sla", at=f"{local_day}T23:30:00-02:00"
    )
    assert granted["ok"]
    assert portal_tokens.usage_report(tconn, on_date=local_day.isoformat())["total_used"] == 0
    assert portal_tokens.usage_report(tconn, on_date=utc_day.isoformat())["total_used"] == 1
    # A second presentation later that UTC day is limited even
    # though its local date still reads the day before.
    again = portal_tokens.verify_token(tconn, token, scope="sla", at=f"{local_day}T23:45:00-02:00")
    assert again["reason"] == "rate_limited"


def test_denials_spend_nothing_and_do_not_stamp_last_used(
    tconn: sqlite3.Connection,
) -> None:
    created = issue(tconn, scopes=("statements",), daily_limit=5)
    token = str(created["token"])
    granted_at = "2027-12-26T10:00:00Z"
    assert portal_tokens.verify_token(tconn, token, scope="statements", at=granted_at)["ok"]
    portal_tokens.verify_token(tconn, token, scope="invoices", at="2027-12-26T11:00:00Z")
    portal_tokens.verify_token(tconn, "flp_unknown", scope="statements", at="2027-12-26T12:00:00Z")
    fetched = portal_tokens.get_token(tconn, int(created["id"]))
    assert fetched["last_used_at"] == granted_at
    report = portal_tokens.usage_report(tconn, on_date="2027-12-26")
    assert report["total_used"] == 1


def test_access_log_combined_filters_and_pagination(tconn: sqlite3.Connection) -> None:
    acme = issue(tconn, scopes=("statements",))
    beta = issue(tconn, "BETA", scopes=("statements",))
    for created, scope in (
        (acme, "statements"),
        (acme, "invoices"),
        (beta, "statements"),
        (acme, "statements"),
    ):
        portal_tokens.verify_token(tconn, str(created["token"]), scope=scope)
    portal_tokens.verify_token(tconn, "flp_unknown", scope="sla")
    everything = portal_tokens.access_log(tconn)
    assert len(everything) == 5
    acme_granted = portal_tokens.access_log(tconn, customer_code="acme", outcome="granted")
    assert [entry["token_id"] for entry in acme_granted] == [acme["id"], acme["id"]]
    beta_only = portal_tokens.access_log(tconn, token_id=int(beta["id"]))
    assert len(beta_only) == 1 and beta_only[0]["customer_code"] == "BETA"
    # Pages tile the whole log newest-first without overlap.
    pages = [portal_tokens.access_log(tconn, limit=2, offset=offset) for offset in (0, 2, 4)]
    assert [entry["id"] for page in pages for entry in page] == [
        entry["id"] for entry in everything
    ]
    assert portal_tokens.access_log(tconn, customer_code="NOPE") == []


def test_access_log_argument_validation(tconn: sqlite3.Connection) -> None:
    for kwargs in (
        {"outcome": "maybe"},
        {"token_id": True},
        {"token_id": 0},
        {"limit": 0},
        {"offset": -1},
    ):
        with pytest.raises(ValidationError):
            portal_tokens.access_log(tconn, **kwargs)  # type: ignore[arg-type]


def test_list_tokens_filters_order_and_pagination(tconn: sqlite3.Connection) -> None:
    first = issue(tconn, label="first")
    second = issue(tconn, "BETA", label="second")
    third = issue(tconn, label="third")
    portal_tokens.revoke_token(tconn, int(second["id"]))
    listed = portal_tokens.list_tokens(tconn)
    assert [entry["label"] for entry in listed] == ["third", "second", "first"]
    assert [e["id"] for e in portal_tokens.list_tokens(tconn, status="revoked")] == [second["id"]]
    assert [e["id"] for e in portal_tokens.list_tokens(tconn, customer_code="acme")] == [
        third["id"],
        first["id"],
    ]
    page = portal_tokens.list_tokens(tconn, limit=1, offset=1)
    assert [entry["label"] for entry in page] == ["second"]
    with pytest.raises(ValidationError):
        portal_tokens.list_tokens(tconn, status="expired")  # derived, not stored


def test_usage_report_at_limit_floor_and_revoked_included(
    tconn: sqlite3.Connection,
) -> None:
    created = issue(tconn, daily_limit=2)
    token = str(created["token"])
    portal_tokens.verify_token(tconn, token, scope="sla", at="2027-12-26T09:00:00Z")
    portal_tokens.verify_token(tconn, token, scope="sla", at="2027-12-26T10:00:00Z")
    portal_tokens.revoke_token(tconn, int(created["id"]))
    report = portal_tokens.usage_report(tconn, on_date="2027-12-26T23:00:00-02:00")
    assert report["date"] == "2027-12-27"  # offset normalised to UTC day
    assert report["total_used"] == 0
    report = portal_tokens.usage_report(tconn, on_date="2027-12-26")
    (entry,) = report["tokens"]
    assert entry["status"] == "revoked" and entry["used"] == 2
    assert entry["remaining"] == 0 and report["at_limit_count"] == 1
    # Usage recorded above a since-lowered limit floors remaining at
    # zero instead of going negative.
    tconn.execute("UPDATE portal_tokens SET daily_limit = 1 WHERE id = ?", (created["id"],))
    tconn.commit()
    report = portal_tokens.usage_report(tconn, on_date="2027-12-26")
    assert report["tokens"][0]["remaining"] == 0
    assert report["at_limit_count"] == 1
    with pytest.raises(ValidationError):
        portal_tokens.usage_report(tconn, on_date="26/12/2026")
    with pytest.raises(ValidationError):
        portal_tokens.usage_report(tconn, on_date="")


def test_expiring_tokens_window_order_and_exclusions(tconn: sqlite3.Connection) -> None:
    later = issue(tconn, label="later", valid_days=20)
    issue(tconn, label="sooner", valid_days=5)
    issue(tconn, label="never")
    revoked = issue(tconn, label="revoked", valid_days=3)
    portal_tokens.revoke_token(tconn, int(revoked["id"]))
    report = portal_tokens.expiring_tokens(tconn, within_days=20)
    assert [entry["label"] for entry in report["tokens"]] == ["sooner", "later"]
    assert report["expiring_count"] == 2 and report["expired_count"] == 0
    assert [e["label"] for e in portal_tokens.expiring_tokens(tconn, within_days=5)["tokens"]] == [
        "sooner"
    ]
    assert portal_tokens.expiring_tokens(tconn, within_days=4)["tokens"] == []
    assert portal_tokens.expiring_tokens(tconn, within_days=3650)["expiring_count"] == 2
    with pytest.raises(ValidationError):
        portal_tokens.expiring_tokens(tconn, within_days=3651)
    # An already-expired active token sorts first and counts apart.
    tconn.execute(
        "UPDATE portal_tokens SET expires_at = '2000-01-01T00:00:00Z' WHERE id = ?",
        (later["id"],),
    )
    tconn.commit()
    report = portal_tokens.expiring_tokens(tconn, within_days=0)
    assert [entry["label"] for entry in report["tokens"]] == ["later"]
    assert report["expired_count"] == 1 and report["expiring_count"] == 0


def test_seeded_verify_invariant(tconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    tokens = [
        issue(tconn, scopes=("statements", "sla"), daily_limit=3),
        issue(tconn, "BETA", scopes=("invoices",), daily_limit=2),
    ]
    granted = 0
    attempts = 0
    for _ in range(120):
        created = rng.choice(tokens)
        scope = rng.choice(["statements", "invoices", "sla"])
        day = rng.choice([26, 27, 28])
        hour = rng.randrange(24)
        result = portal_tokens.verify_token(
            tconn,
            str(created["token"]),
            scope=scope,
            at=f"2026-12-{day:02d}T{hour:02d}:00:00Z",
        )
        attempts += 1
        granted += bool(result["ok"])
        if result["ok"]:
            assert result["used_today"] + result["remaining_today"] == result["daily_limit"]
    log = portal_tokens.access_log(tconn, limit=500)
    assert len(log) == attempts
    assert sum(entry["outcome"] == "granted" for entry in log) == granted
    usage_total = sum(
        portal_tokens.usage_report(tconn, on_date=f"2026-12-{day}")["total_used"]
        for day in (26, 27, 28)
    )
    assert usage_total == granted
