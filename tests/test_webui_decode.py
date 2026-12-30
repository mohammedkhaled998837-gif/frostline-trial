"""The screen must never silently mangle characters in a form post."""

from __future__ import annotations

import http.client
import threading
from pathlib import Path

import pytest

from frostline import webui
from frostline.errors import ValidationError

BOUNDARY = "----frostline-test-boundary"


def _multipart(field: bytes, value: bytes) -> bytes:
    return (
        b"--" + BOUNDARY.encode() + b"\r\n"
        b'Content-Disposition: form-data; name="' + field + b'"\r\n\r\n' + value + b"\r\n"
        b"--" + BOUNDARY.encode() + b"--\r\n"
    )


def test_multipart_field_with_invalid_bytes_is_refused_not_mangled() -> None:
    body = _multipart(b"customer_name", b"Alban \xff\xfe")
    with pytest.raises(ValidationError, match="not valid UTF-8"):
        webui._parse_multipart(body, f"multipart/form-data; boundary={BOUNDARY}")


def test_multipart_header_with_invalid_bytes_is_refused_not_mangled() -> None:
    body = _multipart(b"customer_\xffname", b"value")
    with pytest.raises(ValidationError, match="not valid UTF-8"):
        webui._parse_multipart(body, f"multipart/form-data; boundary={BOUNDARY}")


def test_multipart_arabic_value_is_preserved_exactly() -> None:
    body = _multipart(b"customer_name", "ألبان النيل".encode())
    form = webui._parse_multipart(body, f"multipart/form-data; boundary={BOUNDARY}")
    assert form["customer_name"] == "ألبان النيل"


def test_urlencoded_post_with_invalid_bytes_gets_plain_400(tmp_path: Path) -> None:
    server = webui.make_server(str(tmp_path / "warehouse.db"), port=0, actor="sam")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(
            "POST",
            "/orders",
            body=b"customer_code=\xff\xfe&reference=ORD-1",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = conn.getresponse()
        text = response.read().decode("utf-8")
        assert response.status == 400
        assert "not valid UTF-8" in text
        assert "�" not in text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
