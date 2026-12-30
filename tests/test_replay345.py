"""Review replay fixes 3, 4, 5: buttons by state, duplicate
payment reference, xlsx message."""

from __future__ import annotations

import sqlite3

import pytest

from billing_helpers import seed_january_activity
from frostline import webui_billing, webui_pages, webui_payments
from frostline.errors import ValidationError
from frostline.import_text import decode_import_bytes
from test_webui_payments import CARD_FORM, PERIOD_FORM


def _order(status: str) -> dict:
    return {"reference": "ORD-1", "customer_code": "ACME", "status": status, "lines": []}


@pytest.mark.parametrize(
    ("status", "shown", "hidden"),
    [
        ("draft", ["confirm"], ["pick", "pack", "ship"]),
        ("confirmed", ["pick"], ["confirm", "ship"]),
        ("picking", ["pack"], ["confirm", "ship"]),
        ("packed", ["ship"], ["confirm", "pick", "pack"]),
        ("shipped", [], ["confirm", "pick", "pack", "ship"]),
        ("cancelled", [], ["confirm", "pick", "pack", "ship"]),
    ],
)
def test_order_buttons_only_for_state(status, shown, hidden):
    body = webui_pages.order_page(order=_order(status))
    for action in shown:
        assert f"value='{action}'" in body
    for action in hidden:
        assert f"value='{action}'" not in body


def test_same_transfer_reference_twice_rejected(conn: sqlite3.Connection) -> None:
    seed_january_activity(conn)
    webui_billing.handle_rate_card(conn, dict(CARD_FORM), "sam")
    draft = webui_billing.handle_generate(conn, dict(PERIOD_FORM), "sam")
    issued = webui_billing.handle_issue(conn, {"number": str(draft["number"])}, "sam")
    form = {
        "number": str(issued["number"]),
        "amount": "100.00",
        "method": "bank",
        "reference": "TRX-7788",
        "received_on": "",
    }
    webui_payments.handle_payment(conn, dict(form), "sam")
    with pytest.raises(ValidationError, match="TRX-7788"):
        webui_payments.handle_payment(conn, dict(form), "sam")
    count = conn.execute("SELECT COUNT(*) FROM payments WHERE reference = 'TRX-7788'").fetchone()[0]
    assert count == 1


def test_xlsx_bytes_say_excel_not_windows1256() -> None:
    payload = b"PK\x03\x04" + b"\x14\x00\x06\x00\x08\x00" + bytes(range(256))
    with pytest.raises(ValidationError) as caught:
        decode_import_bytes(payload)
    message = str(caught.value)
    assert "Excel" in message
    assert "CSV UTF-8" in message
    assert "Windows-1256" not in message
