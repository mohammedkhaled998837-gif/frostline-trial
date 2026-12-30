"""Shared shell and rendering helpers for the local Frostline screen.

Every screen module builds its page body from these helpers, so
escaping, the navigation shell, tables, money formatting, and the
per-request form token behave identically on every page. The
screens themselves live in :mod:`frostline.webui_pages` (today,
receiving, orders) and :mod:`frostline.webui_pages_import_billing`
(file import, invoices); both are re-exported from
:mod:`frostline.webui_pages` so callers keep one entry point.
"""

from __future__ import annotations

import html
from contextvars import ContextVar
from typing import Any

from frostline import webui_security

Record = dict[str, Any]

__all__ = [
    "Record",
    "Safe",
    "banner",
    "esc",
    "invoice_status_label",
    "link",
    "money",
    "page",
    "set_form_token",
    "table",
    "token_field",
]

# The per-server form token for the request being rendered. The HTTP
# handler sets it before rendering any page, so every POST form the
# screen serves carries the hidden field the POST guard checks,
# without threading a token argument through every renderer.
_FORM_TOKEN: ContextVar[str] = ContextVar("frostline_form_token", default="")


def set_form_token(token: str) -> None:
    """Remember this server's form token for the current request."""
    _FORM_TOKEN.set(token)


def token_field() -> str:
    """Hidden form-token input for one POST form (empty outside a request)."""
    token = _FORM_TOKEN.get()
    return webui_security.form_token_field(token) if token else ""


_STYLE = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:62rem;padding:0 1rem;color:#14202b}
nav a{margin-right:1rem} table{border-collapse:collapse;margin:.6rem 0 1.4rem}
th,td{border:1px solid #b9c6d0;padding:.35rem .6rem;text-align:left}
th{background:#e8f0f5} .error{background:#fdecea;border:1px solid #c0392b;padding:.8rem}
.notice{background:#eaf7ea;border:1px solid #2e7d32;padding:.8rem}
label{display:block;margin:.5rem 0} input,select,textarea{padding:.35rem;min-width:16rem}
button{padding:.45rem 1rem;margin:.3rem .3rem .3rem 0} .warn{color:#b03a2e;font-weight:600}
"""


def esc(value: object) -> str:
    """Escape one value for HTML text or attribute context."""
    return html.escape("" if value is None else str(value), quote=True)


def page(title: str, body: str, *, actor: str) -> str:
    """Wrap page body in the shared shell with navigation."""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{esc(title)} - Frostline</title><style>{_STYLE}</style></head><body>"
        "<header><strong>Frostline cold store</strong> "
        f"<span>operator: {esc(actor)}</span><nav>"
        "<a href='/'>Today</a><a href='/setup'>Set up</a>"
        "<a href='/receive'>Receive goods</a>"
        "<a href='/orders'>Orders</a><a href='/orders/import'>Import orders</a>"
        "<a href='/import'>Import a file</a>"
        "<a href='/temperature-proof'>Temperature proof</a>"
        "<a href='/billing'>Billing</a>"
        "<a href='/invoices'>Invoices</a>"
        "<a href='/payments'>Payments</a></nav></header>"
        f"<main><h1>{esc(title)}</h1>{body}</main></body></html>"
    )


def banner(message: str, *, error: bool = False) -> str:
    """A plain-language result or problem box; empty when no message."""
    if not message:
        return ""
    css = "error" if error else "notice"
    heading = "That did not work" if error else "Done"
    return f"<div class='{css}'><strong>{heading}:</strong> {esc(message)}</div>"


def table(headers: list[str], rows: list[list[object]]) -> str:
    """Render a simple table; cells may carry pre-built safe HTML only
    when the caller built them from escaped parts (links and forms)."""
    head = "".join(f"<th>{esc(header)}</th>" for header in headers)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{cell if isinstance(cell, Safe) else esc(cell)}</td>" for cell in row)
        body_rows.append(f"<tr>{cells}</tr>")
    empty = "" if rows else "<p>Nothing here yet.</p>"
    return f"<table><tr>{head}</tr>{''.join(body_rows)}</table>{empty}"


class Safe(str):
    """HTML already built from escaped parts (links, buttons)."""


def link(href: str, text: str) -> Safe:
    return Safe(f"<a href='{esc(href)}'>{esc(text)}</a>")


def money(cents: object) -> str:
    value = int(str(cents or 0))
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"


def invoice_status_label(invoice: Record) -> str:
    """Status as the operator reads it, naming a part payment.

    The stored status stays ``issued`` (or ``overdue``) until the
    balance reaches zero, so without this a part-paid invoice reads
    exactly like an untouched one.
    """
    status = str(invoice.get("status", ""))
    try:
        paid = int(str(invoice.get("paid_cents") or 0))
        total = int(str(invoice.get("total_cents") or 0))
    except ValueError:
        return status
    if status in ("issued", "overdue") and 0 < paid < total:
        return f"{status} (part-paid)"
    return status
