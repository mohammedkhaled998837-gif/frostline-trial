"""Default webhook HTTP sender and transport-error scrubbing.

Split from ``webhooks_dispatch`` at the transport seam; that module
re-exports these helpers so callers keep one import. The default
sender refuses redirects, so a signed payload only ever reaches the
configured URL, and stored transport errors never carry credentials.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

from frostline.webhooks_common import scrub_secret_lookalikes

_MAX_ERROR_CHARS = 500


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: signed payloads only reach the configured URL."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _urllib_sender(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
    request = urllib.request.Request(  # noqa: S310 - scheme validated at registration
        url, data=body, headers=dict(headers), method="POST"
    )
    # An empty ProxyHandler keeps environment proxies out of the
    # path: a signed payload goes to the configured URL directly,
    # never through whatever http_proxy the host happens to export.
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            response.read(65_536)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


_SIGNATURE_RE = re.compile(r"sha256=[0-9a-fA-F]{32,}")


def _scrub_error(error: str, secret_hash: str) -> str:
    """Transport errors are stored; credentials must not be."""
    cleaned = scrub_secret_lookalikes(error)
    cleaned = _SIGNATURE_RE.sub("sha256=***", cleaned)
    if secret_hash:
        cleaned = cleaned.replace(secret_hash, "***")
    return cleaned[:_MAX_ERROR_CHARS]
