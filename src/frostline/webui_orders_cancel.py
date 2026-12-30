"""Cancel an order from the operator screen, releasing its stock.

Before this page the screen could confirm, pick, pack, and ship an
order but not cancel one: a customer who changed their mind meant
the command line, and until then the FEFO lots stayed reserved and
could not be promised to anyone else.

The screen only offers cancellation while nothing has been picked
yet -- a draft, or a confirmed order whose lots are merely reserved.
Once picking starts the pallet is being built, so the button
disappears and a direct post is refused in plain words; the domain
service (:func:`frostline.orders_shipping.cancel_order`) still does
the actual release, so the screen can never free stock the CLI
would keep held.

Routing (wired by the parent in :mod:`frostline.webui`):

- order page buttons -> :func:`button_html` (empty string when the
  order's state has no cancel button)
- ``GET /order/cancel?ref=...`` -> :func:`cancel_page`
- ``POST /order/cancel`` -> :func:`handle_cancel`
  (fields ``reference``, optional ``reason``)

Both page functions return page-body HTML for ``webui_pages.page``
to wrap.
"""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import quote

from frostline import orders, webui_pages
from frostline.errors import StateError, ValidationError
from frostline.orders_shipping import cancel_order

Record = dict[str, Any]

_CANCELLABLE_STATES = ("draft", "confirmed")


def cancellable_states() -> tuple[str, ...]:
    """Order states the screen offers a cancel button for."""
    return _CANCELLABLE_STATES


def is_cancellable(order: Record) -> bool:
    """True while the order is still a draft or merely reserved."""
    return str(order.get("status", "")) in _CANCELLABLE_STATES


def button_html(order: Record) -> str:
    """Cancel form for the order page, or '' when not cancellable.

    Drafts hold no stock, so their button says so; a confirmed
    order's button names the reserved units cancelling will free.
    """
    if not is_cancellable(order):
        return ""
    reference = webui_pages.esc(order.get("reference", ""))
    if order.get("status") == "confirmed":
        label = "Cancel order and release reserved stock"
    else:
        label = "Cancel order"
    return (
        "<form method='post' action='/order/cancel' style='display:inline'>"
        + webui_pages.token_field()
        + f"<input type='hidden' name='reference' value='{reference}'>"
        "<label>Reason (optional) <input name='reason'></label>"
        f"<button>{webui_pages.esc(label)}</button></form>"
    )


def _reserved_units(order: Record) -> int:
    total = 0
    for line in order.get("lines", []):
        for allocation in line.get("allocations", []):
            if allocation.get("status") == "reserved":
                total += int(allocation.get("qty_units", 0))
    return total


def _reference(form: dict[str, str]) -> str:
    reference = form.get("reference", "").strip() or form.get("ref", "").strip()
    if not reference:
        raise ValidationError("choose an order to cancel first")
    return reference


def _refusal(order: Record) -> str:
    return (
        f"order {order.get('reference', '')} is {order.get('status', '')} and "
        "cannot be cancelled from the screen; only draft or confirmed "
        "orders can be cancelled, before picking starts"
    )


def cancel_page(conn: sqlite3.Connection, form: dict[str, str]) -> str:
    """Confirmation body: what cancelling frees, or why it cannot."""
    order = orders.get_order(conn, _reference(form))
    reference = webui_pages.esc(order.get("reference", ""))
    status = webui_pages.esc(order.get("status", ""))
    heading = f"<p>Order {reference} - status <strong>{status}</strong></p>"
    if not is_cancellable(order):
        return heading + f"<p>{webui_pages.esc(_refusal(order))}.</p>"
    reserved = _reserved_units(order)
    if reserved:
        effect = (
            f"Cancelling releases {reserved} reserved unit(s) back to "
            "available stock, so those lots can be promised to other orders."
        )
    else:
        effect = "This order holds no reserved stock, so cancelling frees nothing."
    return heading + f"<p>{webui_pages.esc(effect)}</p>" + button_html(order)


def handle_cancel(conn: sqlite3.Connection, form: dict[str, str], actor: str) -> str:
    """Cancel a draft/confirmed order; returns the result page body.

    Raises :class:`StateError` once picking has started (or the
    order is packed, shipped, delivered, or already cancelled),
    leaving the order and its reservations untouched.
    """
    reference = _reference(form)
    order = orders.get_order(conn, reference)
    if not is_cancellable(order):
        raise StateError(_refusal(order))
    result = cancel_order(
        conn,
        str(order["reference"]),
        reason=form.get("reason", "").strip() or None,
        actor=actor,
    )
    released = int(result.get("released_units", 0))
    link = webui_pages.link(
        f"/order?ref={quote(str(result['reference']))}", str(result["reference"])
    )
    return (
        webui_pages.banner(
            f"Order {result['reference']} cancelled; "
            f"{released} reserved unit(s) released back to available stock."
        )
        + f"<p>Back to order {link}.</p>"
    )


# The parent may route the post as an order action instead.
cancel_action = handle_cancel

__all__ = [
    "button_html",
    "cancel_action",
    "cancel_page",
    "cancellable_states",
    "handle_cancel",
    "is_cancellable",
]
