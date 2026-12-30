"""Deep boundary tests: error tracking DSN shapes, bounds, redaction.

Split from test_deep_ops10.py at the domain seam.
"""

from __future__ import annotations

import json
import random
from collections.abc import Mapping
from typing import Any

import pytest

from frostline import error_tracking
from frostline.errors import ValidationError

WEBHOOK = "https://errors.example.invalid/hook"
DSN = "https://publickey123@o42.ingest.example.invalid/4507"


class FakeTransport:
    """Records deliveries; can fail on chosen call numbers."""

    def __init__(self, fail_calls: set[int] | None = None) -> None:
        self.fail_calls = fail_calls or set()
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> None:
        self.calls.append((url, body, dict(headers), timeout))
        if len(self.calls) in self.fail_calls:
            raise OSError("connection refused")


def report(
    transport: FakeTransport,
    env: dict[str, str],
    exc: BaseException | None = None,
    context: dict[str, Any] | None = None,
) -> bool:
    return error_tracking.report_error(
        exc or ValidationError("boom"),
        context={} if context is None else context,
        environ=env,
        transport=transport,
    )


@pytest.mark.parametrize(
    ("dsn", "expected_url"),
    [
        ("https://key@[2001:db8::1]:9000/7", "https://[2001:db8::1]:9000/api/7/envelope/"),
        (
            "https://key@host.example.invalid/4507/",
            "https://host.example.invalid/api/4507/envelope/",
        ),
        (
            "http://key@sentry.internal/a/b/9",
            "http://sentry.internal/a/b/api/9/envelope/",
        ),
        (
            "HTTPS://key@HOST.Example.INVALID/0042",
            "https://host.example.invalid/api/0042/envelope/",
        ),
    ],
)
def test_sentry_dsn_valid_variants(dsn: str, expected_url: str) -> None:
    transport = FakeTransport()
    assert report(transport, {"FROSTLINE_SENTRY_DSN": dsn})
    assert transport.calls[0][0] == expected_url


@pytest.mark.parametrize(
    "dsn",
    [
        "https://key@host.example.invalid/4507?x=1",  # query
        "https://key@host.example.invalid:99999/4507",  # port out of range
        "https://key@host.example.invalid:abc/4507",  # port not numeric
        "https://key @host.example.invalid/4507",  # whitespace inside
        "https://key@host.example.invalid/",  # no project id
        "https://key@host.example.invalid/45a07",  # project not numeric
        "https://key@/4507",  # no host
        "https://key@host.example.invalid/45\n07",  # control character
    ],
)
def test_sentry_dsn_invalid_variants_ignored(dsn: str) -> None:
    transport = FakeTransport()
    assert not report(transport, {"FROSTLINE_SENTRY_DSN": dsn})
    assert transport.calls == []


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@errors.example.invalid/hook",  # credentials
        "https://errors.example.invalid/hook#frag",  # fragment
        "https://errors.example.invalid/ho ok",  # whitespace
        "https://errors.example.invalid:99999/hook",  # bad port
        "https://errors.example.invalid/hook\x7f",  # DEL control
    ],
)
def test_webhook_url_invalid_variants_ignored(url: str) -> None:
    transport = FakeTransport()
    assert not report(transport, {"FROSTLINE_ERROR_WEBHOOK_URL": url})
    assert transport.calls == []


def test_webhook_token_header_injection_refused_and_trimmed() -> None:
    transport = FakeTransport()
    env = {
        "FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK,
        "FROSTLINE_ERROR_WEBHOOK_TOKEN": "abc\r\nX-Injected: 1",
    }
    assert not report(transport, env)
    assert transport.calls == []
    transport = FakeTransport()
    env["FROSTLINE_ERROR_WEBHOOK_TOKEN"] = "  spaced-token  "
    assert report(transport, env)
    assert transport.calls[0][2]["Authorization"] == "Bearer spaced-token"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 3.0),
        ("-2", 3.0),
        ("inf", 3.0),
        ("nan", 3.0),
        (" 2.5 ", 2.5),
        ("1e2", 30.0),
        ("30", 30.0),
        ("30.5", 30.0),
    ],
)
def test_timeout_env_boundaries(raw: str, expected: float) -> None:
    transport = FakeTransport()
    env = {
        "FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK,
        "FROSTLINE_ERROR_WEBHOOK_TIMEOUT_SECONDS": raw,
    }
    assert report(transport, env)
    assert transport.calls[0][3] == expected


def test_context_structural_bounds() -> None:
    context: dict[str, Any] = {f"field_{index}": index for index in range(30)}
    context["long"] = "y" * 900
    context["nested"] = {"a": {"b": {"c": {"d": {"e": "too deep"}}}}}
    context["tuple"] = (1, "two", 3.5)
    context["nonfinite"] = float("inf")
    context["flag"] = True
    built = error_tracking.build_error_report(ValidationError("boom"), context)
    bounded = built["context"]
    assert len(bounded) == 20  # item cap keeps the first twenty
    report_built = error_tracking.build_error_report(
        ValidationError("boom"),
        {
            "long": "y" * 900,
            "nested": context["nested"],
            "tuple": context["tuple"],
            "nonfinite": float("inf"),
            "flag": True,
            7: "int key",
        },
    )
    bounded = report_built["context"]
    assert bounded["long"] == "y" * 500
    assert bounded["nested"]["a"]["b"]["c"] == "..."
    assert bounded["tuple"] == [1, "two", 3.5]
    assert bounded["nonfinite"] == "<float>"  # not JSON-finite: placeholder
    assert bounded["flag"] is True
    assert bounded["7"] == "int key"
    json.dumps(report_built)  # the whole report stays serialisable


def test_message_truncation_boundary() -> None:
    exact = error_tracking.build_error_report(ValidationError("x" * 500), {})
    assert exact["error"]["message"] == "x" * 500
    over = error_tracking.build_error_report(ValidationError("x" * 501), {})
    assert over["error"]["message"] == "x" * 500 + "..."


def test_oversized_context_truncates_payload_both_sinks() -> None:
    context = {
        f"field_{index}": {f"inner_{inner}": "z" * 500 for inner in range(20)}
        for index in range(20)
    }
    transport = FakeTransport()
    env = {"FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK, "FROSTLINE_SENTRY_DSN": DSN}
    assert report(transport, env, context=context)
    webhook_body, sentry_body = transport.calls[0][1], transport.calls[1][1]
    assert len(webhook_body) <= 16_384
    assert json.loads(webhook_body)["context"] == {"truncated": True}
    payload = sentry_body.decode("utf-8").strip().split("\n")[2]
    assert json.loads(payload)["extra"] == {"context": {"truncated": True}}


def test_sentry_envelope_unicode_message_round_trips() -> None:
    transport = FakeTransport()
    exc = ValidationError("غرفة التجميد مغلقة — café fermé")
    assert report(transport, {"FROSTLINE_SENTRY_DSN": DSN}, exc=exc)
    head, item, payload = transport.calls[0][1].decode("utf-8").strip().split("\n")
    # Item length is the payload's byte length, whatever the text.
    assert json.loads(item)["length"] == len(payload.encode("utf-8"))
    event = json.loads(payload)
    assert event["event_id"] == json.loads(head)["event_id"]
    assert len(event["event_id"]) == 32
    assert event["release"].startswith("frostline@")
    assert "café" in event["exception"]["values"][0]["value"]


def test_configured_secrets_scrubbed_from_text_both_sinks() -> None:
    transport = FakeTransport()
    env = {
        "FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK,
        "FROSTLINE_ERROR_WEBHOOK_TOKEN": "hook-secret-9",
        "FROSTLINE_SENTRY_DSN": DSN,
    }
    exc = ValidationError("failed: hook-secret-9 and publickey123 leaked")
    context = {"note": "saw hook-secret-9", "other": "saw publickey123"}
    assert report(transport, env, exc=exc, context=context)
    webhook_body = transport.calls[0][1].decode("utf-8")
    assert "hook-secret-9" not in webhook_body
    assert "***" in webhook_body
    sentry_payload = transport.calls[1][1].decode("utf-8").strip().split("\n")[2]
    assert "publickey123" not in sentry_payload
    assert "hook-secret-9" in sentry_payload  # only its own sink's secret is scrubbed


@pytest.mark.parametrize(
    "key",
    [
        "dsn",
        "Authorization",
        "private_key",
        "session_id",
        "cookie_jar",
        "bearer_value",
        "credential_file",
        "passwd",
        "token_count",
    ],
)
def test_redaction_key_fragments(key: str) -> None:
    built = error_tracking.build_error_report(
        ValidationError("boom"), {key: "sensitive", "monkey": "kept", "actor": "sam"}
    )
    assert built["context"][key] == "***"
    assert built["context"]["monkey"] == "kept"
    assert built["context"]["actor"] == "sam"


def test_first_sink_failure_second_still_delivers() -> None:
    transport = FakeTransport(fail_calls={1})
    env = {"FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK, "FROSTLINE_SENTRY_DSN": DSN}
    assert report(transport, env) is True
    assert [call[0] for call in transport.calls] == [
        WEBHOOK,
        "https://o42.ingest.example.invalid/api/4507/envelope/",
    ]
    transport = FakeTransport(fail_calls={2})
    assert report(transport, env) is True
    assert len(transport.calls) == 2


def test_seeded_report_invariant() -> None:
    rng = random.Random(4242)
    secret_keys = ["api_token", "password", "dsn", "session_cookie"]
    for trial in range(40):
        secret = f"secret-{trial}-{rng.randrange(10**6)}"
        context: dict[str, Any] = {"actor": "sam", "trial": trial}
        for key in rng.sample(secret_keys, rng.randrange(1, 4)):
            context[key] = secret
        context["note"] = rng.choice(["plain", "x" * rng.randrange(2000)])
        transport = FakeTransport()
        env = {"FROSTLINE_ERROR_WEBHOOK_URL": WEBHOOK, "FROSTLINE_SENTRY_DSN": DSN}
        assert report(transport, env, context=context)
        webhook_body = transport.calls[0][1]
        assert secret.encode() not in webhook_body
        assert len(webhook_body) <= 16_384
        payload = transport.calls[1][1].decode("utf-8").strip().split("\n")[2]
        assert secret not in payload
        json.loads(webhook_body)
        json.loads(payload)
