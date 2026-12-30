"""POST guard for the operator screen: same-site forms only.

The screen listens on 127.0.0.1 and has no login, exactly like the
command line on the same machine. That leaves one hole a terminal
does not have: any web page the operator visits in the same browser
could POST a form at the screen and receive stock, ship an order or
issue an invoice without the operator touching Frostline.

Two checks close it, and both must pass before any POST is honoured:

- The request must be addressed to this machine: the ``Host`` header
  names 127.0.0.1 or localhost (any port), and the ``Origin`` header,
  when the browser sends one, names the same. A foreign Origin or
  Host means the form came from another site.
- The form must carry the per-server token: a secret generated when
  the screen starts, embedded as a hidden field in every form the
  screen renders. Another site cannot read the screen's pages, so it
  cannot know the token to send back.

Refusals raise :class:`ValidationError` with a plain message, the
same way every other screen refusal is shown.
"""

from __future__ import annotations

import html
import secrets
from collections.abc import Mapping
from urllib.parse import urlparse

from frostline.errors import ValidationError

TOKEN_FIELD = "form_token"  # noqa: S105 - a field name, not a secret
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def new_form_token() -> str:
    """A fresh secret for one run of the screen."""
    return secrets.token_urlsafe(32)


def form_token_field(token: str) -> str:
    """Hidden input carrying the token; put one inside every form."""
    return f"<input type='hidden' name='{TOKEN_FIELD}' value='{html.escape(token, quote=True)}'>"


def _header(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return value.strip()
    return ""


def _host_name(authority: str) -> str:
    """Hostname from a Host header value, port and brackets removed."""
    authority = authority.strip().lower()
    if authority.startswith("["):
        end = authority.find("]")
        return authority[1:end] if end > 0 else authority
    return authority.split(":", 1)[0]


def _origin_host(origin: str) -> str:
    parsed = urlparse(origin)
    return (parsed.hostname or "").lower()


def validate_post(headers: Mapping[str, str], form: Mapping[str, str], token: str) -> None:
    """Refuse a POST that did not come from this screen's own forms.

    ``headers`` is the request's header mapping (any casing), ``form``
    the parsed form fields, ``token`` the secret for this server run.
    Returns quietly when the POST may proceed.
    """
    if _host_name(_header(headers, "host")) not in LOCAL_HOSTS:
        raise ValidationError(
            "this form came from another site, not from the Frostline "
            "screen on this machine, so nothing was changed"
        )
    origin = _header(headers, "origin")
    if origin and _origin_host(origin) not in LOCAL_HOSTS:
        raise ValidationError(
            "this form came from another site, not from the Frostline "
            "screen on this machine, so nothing was changed"
        )
    sent = form.get(TOKEN_FIELD, "")
    if not sent or not secrets.compare_digest(sent, token):
        raise ValidationError(
            "this form is missing its form token, so it did not come "
            "from the Frostline screen; open the screen again and "
            "retry, nothing was changed"
        )
