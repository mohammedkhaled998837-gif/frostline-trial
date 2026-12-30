"""A Billing refusal must keep the operator on the Billing page.

Step 8 of the working day previews the contract month. Typing the
period the way the contract writes it (01/12/2026) or mistyping the
customer code on the price-list form used to land on a bare Problem
page: every typed date and price was gone, and the operator had to
find their way back to Billing and retype the lot before correcting
one field.
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

from frostline import db as db_module
from frostline import webui
from helpers import seed_customer


def test_billing_refusals_keep_the_typed_form(tmp_path: Path) -> None:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    seed_customer(conn, "HARBOUR", name="Harbour Foods")
    conn.commit()
    conn.close()
    server = webui.make_server(str(db_path), port=0, actor="sam")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])

        def request(method: str, path: str, body: str = "") -> tuple[int, str]:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            text = response.read().decode("utf-8")
            connection.close()
            return response.status, text

        status, page = request("GET", "/billing")
        assert status == 200
        match = re.search(r"name='form_token' value='([^']+)'", page)
        assert match
        token = match.group(1)

        status, body = request(
            "POST",
            "/billing/preview",
            urlencode(
                {
                    "form_token": token,
                    "customer_code": "HARBOUR",
                    "period_start": "01/12/2026",
                    "period_end": "2026-12-31",
                    "rate_card_id": "",
                }
            ),
        )
        assert status == 200
        assert "Preview charges" in body
        assert "value='01/12/2026'" in body
        assert "value='2026-12-31'" in body

        status, body = request(
            "POST",
            "/billing/rate-card",
            urlencode(
                {
                    "form_token": token,
                    "name": "Harbour 2027",
                    "customer_code": "HARBOR",
                    "effective_from": "2027-01-01",
                    "effective_to": "",
                    "storage": "0.11",
                    "receiving": "0.55",
                    "picking": "0.33",
                    "shipping": "5.50",
                    "min_charge": "0",
                    "tax_percent": "10",
                }
            ),
        )
        assert status == 200
        assert "Save price list" in body
        assert "value='Harbour 2027'" in body
        assert "value='HARBOR'" in body
        assert "value='0.11'" in body
        assert "value='5.50'" in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
