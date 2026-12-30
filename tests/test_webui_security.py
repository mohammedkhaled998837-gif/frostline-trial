"""Screen POST guard: foreign origin/host and missing token refused.

The screen listens on this machine only and has no login, so any web
page the operator happens to visit could otherwise POST a form at it
and receive stock or ship an order. These tests pin the refusal: a
POST is only honoured when it comes from the screen itself (local
Host, local or absent Origin) and carries the per-server form token.
"""

from __future__ import annotations

import pytest

from frostline.errors import ValidationError
from frostline.webui_security import (
    TOKEN_FIELD,
    form_token_field,
    new_form_token,
    validate_post,
)

TOKEN = "test-token-value"


def local_headers(**extra: str) -> dict[str, str]:
    headers = {"Host": "127.0.0.1:8765"}
    headers.update(extra)
    return headers


def test_token_is_long_and_unique_per_server() -> None:
    first, second = new_form_token(), new_form_token()
    assert len(first) >= 32
    assert first != second


def test_form_token_field_is_hidden_and_escaped() -> None:
    field = form_token_field('a"b<c>')
    assert "type='hidden'" in field
    assert f"name='{TOKEN_FIELD}'" in field
    assert 'a"b<c>' not in field
    assert "&quot;" in field


def test_local_post_with_token_is_accepted() -> None:
    validate_post(local_headers(), {TOKEN_FIELD: TOKEN}, TOKEN)
    validate_post(
        local_headers(Origin="http://127.0.0.1:8765"),
        {TOKEN_FIELD: TOKEN},
        TOKEN,
    )
    validate_post(
        {"Host": "localhost:9999", "Origin": "http://localhost:9999"},
        {TOKEN_FIELD: TOKEN},
        TOKEN,
    )


def test_foreign_origin_is_refused_even_with_token() -> None:
    with pytest.raises(ValidationError, match="another site"):
        validate_post(
            local_headers(Origin="https://evil.example"),
            {TOKEN_FIELD: TOKEN},
            TOKEN,
        )


def test_foreign_host_is_refused_even_with_token() -> None:
    with pytest.raises(ValidationError, match="another site"):
        validate_post({"Host": "evil.example:8765"}, {TOKEN_FIELD: TOKEN}, TOKEN)


def test_missing_host_is_refused() -> None:
    with pytest.raises(ValidationError, match="another site"):
        validate_post({}, {TOKEN_FIELD: TOKEN}, TOKEN)


def test_missing_or_wrong_token_is_refused() -> None:
    with pytest.raises(ValidationError, match="form token"):
        validate_post(local_headers(), {}, TOKEN)
    with pytest.raises(ValidationError, match="form token"):
        validate_post(local_headers(), {TOKEN_FIELD: "guessed"}, TOKEN)
    with pytest.raises(ValidationError, match="form token"):
        validate_post(local_headers(), {TOKEN_FIELD: ""}, TOKEN)


def test_header_names_are_case_insensitive() -> None:
    validate_post(
        {"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765"},
        {TOKEN_FIELD: TOKEN},
        TOKEN,
    )
    with pytest.raises(ValidationError, match="another site"):
        validate_post(
            {"HOST": "127.0.0.1:8765", "ORIGIN": "https://evil.example"},
            {TOKEN_FIELD: TOKEN},
            TOKEN,
        )
