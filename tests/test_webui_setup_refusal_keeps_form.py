"""A Set up refusal must keep what the operator typed.

Step 1 of the working day fills six setup forms from the food-safety
plan and the customer contract. Mistyping one field -- the target
temperature, or the price-list start date the way the contract
writes it (01/12/2026) -- used to re-render the setup page with
every box blank, so the operator retyped the whole form, prices
included, before correcting the one field that was wrong.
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


def test_setup_refusals_keep_the_typed_form(tmp_path: Path) -> None:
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

        status, page = request("GET", "/setup")
        assert status == 200
        match = re.search(r"name='form_token' value='([^']+)'", page)
        assert match
        token = match.group(1)

        status, body = request(
            "POST",
            "/setup",
            urlencode(
                {
                    "form_token": token,
                    "action": "chamber",
                    "code": "FZ-01",
                    "name": "Freezer 1",
                    "kind": "freezer",
                    "temp_min_c": "-25",
                    "temp_max_c": "-18",
                    "target_c": "minus 21",
                }
            ),
        )
        assert status == 200
        assert "Nothing was saved" in body
        assert "value='FZ-01'" in body
        assert "value='Freezer 1'" in body
        assert "value='-25'" in body
        assert "value='-18'" in body
        assert "value='minus 21'" in body
        assert "<option value='freezer' selected>" in body

        status, body = request(
            "POST",
            "/setup",
            urlencode(
                {
                    "form_token": token,
                    "action": "rate_card",
                    "name": "Harbour 2026",
                    "customer_code": "HARBOUR",
                    "effective_from": "01/12/2026",
                    "effective_to": "",
                    "storage_price": "0.10",
                    "receiving_price": "0.50",
                    "picking_price": "0.30",
                    "shipping_price": "5.00",
                    "min_charge": "0",
                    "tax_percent": "10",
                }
            ),
        )
        assert status == 200
        assert "Nothing was saved" in body
        assert "value='Harbour 2026'" in body
        assert "value='01/12/2026'" in body
        assert "value='0.10'" in body
        assert "value='5.00'" in body
        assert "<option value='HARBOUR' selected>" in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
