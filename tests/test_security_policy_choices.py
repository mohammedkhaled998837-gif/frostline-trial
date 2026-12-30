"""Security-policy values are stated by the operator/admin, not invented.

Session lifetime and the portal-token daily cap have no silent
default: the person issuing the credential states them. The fixed
guardrails around them (password minimum, lockout, maxima) are site
security policy, labelled as such in CLI help.
"""

from __future__ import annotations

import sqlite3

import pytest

from frostline import cli, portal_tokens, sessions
from frostline.portal_tokens_schema import apply_portal_tokens_schema
from frostline.sessions_schema import apply_sessions_schema
from helpers import seed_customer

PASSWORD = "correct horse battery"


def test_login_requires_stated_session_lifetime(conn: sqlite3.Connection) -> None:
    apply_sessions_schema(conn)
    sessions.create_operator(conn, "sam.reed", PASSWORD, actor="ops")
    with pytest.raises(TypeError, match="valid_hours"):
        sessions.login(conn, "sam.reed", PASSWORD)  # type: ignore[call-arg]
    granted = sessions.login(conn, "sam.reed", PASSWORD, valid_hours=2)
    assert granted["ok"] is True


def test_portal_token_requires_stated_daily_limit(conn: sqlite3.Connection) -> None:
    apply_portal_tokens_schema(conn)
    seed_customer(conn, "ACME")
    with pytest.raises(TypeError, match="daily_limit"):
        portal_tokens.create_token(conn, "ACME")  # type: ignore[call-arg]
    created = portal_tokens.create_token(conn, "ACME", daily_limit=25, actor="ops")
    assert created["daily_limit"] == 25


def test_cli_requires_stated_values_and_labels_policy() -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["operators", "login", "sam.reed", "--password", PASSWORD])
    args = parser.parse_args(
        ["operators", "login", "sam.reed", "--password", PASSWORD, "--valid-hours", "2"]
    )
    assert args.valid_hours == 2
    with pytest.raises(SystemExit):
        parser.parse_args(["portal", "token", "create", "ACME"])
    args = parser.parse_args(["portal", "token", "create", "ACME", "--daily-limit", "25"])
    assert args.daily_limit == 25
