"""Optional error-webhook reporting: off by default, redacted, best effort."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from frostline import cli, error_tracking
from frostline.errors import NotFoundError, ValidationError

URL = "https://errors.example.invalid/hook"


class FakeTransport:
    """Records deliveries instead of touching the network."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> None:
        self.calls.append((url, body, dict(headers), timeout))
        if self.fail:
            raise OSError("connection refused")


def test_disabled_without_webhook_url() -> None:
    transport = FakeTransport()
    sent = error_tracking.report_error(
        ValidationError("bad input"), environ={}, transport=transport
    )
    assert sent is False
    assert transport.calls == []


def test_blank_webhook_url_is_disabled() -> None:
    transport = FakeTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: "   "}
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is False
    assert transport.calls == []


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "ftp://example.invalid/hook", "not-a-url", "https://"],
)
def test_non_http_urls_are_ignored(url: str) -> None:
    transport = FakeTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: url}
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is False
    assert transport.calls == []


def test_report_is_sent_as_json_with_error_details() -> None:
    transport = FakeTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: URL}
    exc = NotFoundError("chamber", "FZ-99")
    sent = error_tracking.report_error(
        exc,
        context={"actor": "sam", "command": "chamber", "db": "site.db"},
        environ=env,
        transport=transport,
    )
    assert sent is True
    (url, body, headers, timeout) = transport.calls[0]
    assert url == URL
    assert headers["Content-Type"] == "application/json"
    assert timeout == error_tracking.DEFAULT_TIMEOUT_SECONDS
    payload = json.loads(body)
    assert payload["event"] == "frostline.error"
    assert payload["error"]["type"] == "NotFoundError"
    assert payload["error"]["exit_code"] == 3
    assert "FZ-99" in payload["error"]["message"]
    assert payload["context"] == {"actor": "sam", "command": "chamber", "db": "site.db"}
    assert payload["timestamp"].endswith("Z") or "+" in payload["timestamp"]


def test_context_secrets_are_redacted_including_nested() -> None:
    transport = FakeTransport()
    env = {error_tracking.WEBHOOK_URL_ENV: URL}
    context = {
        "actor": "sam",
        "api_token": "tok-live-123",
        "nested": {"password": "hunter2", "note": "kept"},
        "list": [{"session_cookie": "abc"}],
    }
    assert (
        error_tracking.report_error(
            ValueError("boom"), context=context, environ=env, transport=transport
        )
        is True
    )
    body = transport.calls[0][1].decode("utf-8")
    assert "tok-live-123" not in body
    assert "hunter2" not in body
    assert "abc" not in body
    payload = json.loads(body)
    assert payload["context"]["api_token"] == "***"
    assert payload["context"]["nested"] == {"password": "***", "note": "kept"}
    assert payload["context"]["actor"] == "sam"


def test_bearer_token_goes_in_header_never_payload() -> None:
    transport = FakeTransport()
    env = {
        error_tracking.WEBHOOK_URL_ENV: URL,
        error_tracking.WEBHOOK_TOKEN_ENV: "hook-secret",
    }
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is True
    (_, body, headers, _) = transport.calls[0]
    assert headers["Authorization"] == "Bearer hook-secret"
    assert b"hook-secret" not in body


def test_transport_failure_is_swallowed() -> None:
    transport = FakeTransport(fail=True)
    env = {error_tracking.WEBHOOK_URL_ENV: URL}
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is False
    assert len(transport.calls) == 1


def test_timeout_env_is_parsed_and_clamped() -> None:
    transport = FakeTransport()
    env = {
        error_tracking.WEBHOOK_URL_ENV: URL,
        error_tracking.WEBHOOK_TIMEOUT_ENV: "999",
    }
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is True
    assert transport.calls[0][3] == 30.0

    transport = FakeTransport()
    env[error_tracking.WEBHOOK_TIMEOUT_ENV] = "not-a-number"
    assert error_tracking.report_error(ValueError("x"), environ=env, transport=transport) is True
    assert transport.calls[0][3] == error_tracking.DEFAULT_TIMEOUT_SECONDS


def test_long_messages_are_truncated() -> None:
    report = error_tracking.build_error_report(ValueError("x" * 5000), context={})
    assert len(report["error"]["message"]) <= 503
    assert report["error"]["exit_code"] is None


class _StubCommands:
    """One failing and one succeeding command, no database needed.

    Stubbing discovery keeps these tests about the CLI error path
    itself, independent of every real command group's imports.
    """

    @staticmethod
    def register(subparsers: Any) -> None:
        def boom(args: Any) -> int:
            raise NotFoundError("chamber", "FZ-99")

        def fine(args: Any) -> int:
            return 0

        subparsers.add_parser("boom").set_defaults(handler=boom, needs_db=False)
        subparsers.add_parser("fine").set_defaults(handler=fine, needs_db=False)


def test_cli_reports_expected_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded: list[BaseException] = []

    def fake_report(exc: BaseException, **kwargs: Any) -> bool:
        recorded.append(exc)
        return True

    monkeypatch.setattr(cli, "_command_modules", lambda: [_StubCommands])
    monkeypatch.setattr(cli.error_tracking, "report_error", fake_report)
    code = cli.main(["boom"])
    assert code == 3
    assert len(recorded) == 1
    assert isinstance(recorded[0], NotFoundError)
    assert "error:" in capsys.readouterr().err


def test_cli_success_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[BaseException] = []
    monkeypatch.setattr(cli, "_command_modules", lambda: [_StubCommands])
    monkeypatch.setattr(
        cli.error_tracking,
        "report_error",
        lambda exc, **kwargs: recorded.append(exc) or True,
    )
    assert cli.main(["fine"]) == 0
    assert recorded == []


DSN = "https://publickey123@o42.ingest.example.invalid/4507"


def test_sentry_disabled_without_dsn() -> None:
    transport = FakeTransport()
    assert not error_tracking.report_error(ValidationError("boom"), environ={}, transport=transport)
    assert transport.calls == []


def test_sentry_envelope_delivery() -> None:
    transport = FakeTransport()
    ok = error_tracking.report_error(
        NotFoundError("chamber", "ZZ"),
        context={"actor": "sam", "api_key": "hunter2"},
        environ={"FROSTLINE_SENTRY_DSN": DSN},
        transport=transport,
    )
    assert ok
    (url, body, headers, _timeout) = transport.calls[0]
    assert url == "https://o42.ingest.example.invalid/api/4507/envelope/"
    assert headers["Content-Type"] == "application/x-sentry-envelope"
    assert "sentry_key=publickey123" in headers["X-Sentry-Auth"]
    head, item, payload = body.decode("utf-8").strip().split("\n")
    envelope_headers = json.loads(head)
    assert envelope_headers["dsn"] == DSN
    assert json.loads(item) == {
        "type": "event",
        "length": len(payload.encode("utf-8")),
    }
    event = json.loads(payload)
    assert event["event_id"] == envelope_headers["event_id"]
    assert event["level"] == "error"
    assert event["exception"]["values"] == [
        {"type": "NotFoundError", "value": "chamber not found: 'ZZ'"}
    ]
    # Context is redacted exactly like the webhook report.
    assert event["extra"]["context"]["actor"] == "sam"
    assert "hunter2" not in payload


def test_sentry_self_hosted_prefix_and_port() -> None:
    transport = FakeTransport()
    ok = error_tracking.report_error(
        ValidationError("boom"),
        environ={"FROSTLINE_SENTRY_DSN": "http://key@sentry.internal:9000/prefix/7"},
        transport=transport,
    )
    assert ok
    assert transport.calls[0][0] == "http://sentry.internal:9000/prefix/api/7/envelope/"


@pytest.mark.parametrize(
    "dsn",
    [
        "https://o42.example.invalid/4507",  # no public key
        "https://key:secret@o42.example.invalid/4507",  # password present
        "ftp://key@o42.example.invalid/4507",  # wrong scheme
        "https://key@o42.example.invalid/not-a-project",
        "https://key@o42.example.invalid/4507#frag",
        "not a dsn",
    ],
)
def test_sentry_malformed_dsn_ignored(dsn: str) -> None:
    transport = FakeTransport()
    assert not error_tracking.report_error(
        ValidationError("boom"),
        environ={"FROSTLINE_SENTRY_DSN": dsn},
        transport=transport,
    )
    assert transport.calls == []


def test_sentry_key_scrubbed_from_message() -> None:
    transport = FakeTransport()
    error_tracking.report_error(
        ValidationError("failed with key publickey123 in text"),
        environ={"FROSTLINE_SENTRY_DSN": DSN},
        transport=transport,
    )
    _head, _item, payload = transport.calls[0][1].decode("utf-8").strip().split("\n")
    assert "publickey123" not in payload
    assert "***" in payload


def test_both_sinks_deliver_and_one_failure_is_isolated() -> None:
    transport = FakeTransport()
    ok = error_tracking.report_error(
        ValidationError("boom"),
        environ={
            "FROSTLINE_ERROR_WEBHOOK_URL": URL,
            "FROSTLINE_SENTRY_DSN": DSN,
        },
        transport=transport,
    )
    assert ok
    assert [call[0] for call in transport.calls] == [
        URL,
        "https://o42.ingest.example.invalid/api/4507/envelope/",
    ]
    failing = FakeTransport(fail=True)
    assert not error_tracking.report_error(
        ValidationError("boom"),
        environ={"FROSTLINE_SENTRY_DSN": DSN},
        transport=failing,
    )
