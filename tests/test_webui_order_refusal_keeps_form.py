"""A refused typed order must keep the form to correct.

Step 5 of the working day can type a single order on the Orders
page instead of importing the file. Mistyping the product code
landed on a bare Problem page saying "correct the form and try
again" -- with no form on it -- so the operator hunted back to
Orders and retyped the whole order before fixing one field.
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

from frostline import db as db_module
from frostline import webui
from helpers import seed_chamber, seed_customer, seed_location, seed_product


def test_order_refusal_keeps_the_typed_form(tmp_path: Path) -> None:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn, "FZ-01")
    seed_location(conn, chamber, "A-01-1")
    customer = seed_customer(conn, "HARBOUR")
    seed_product(conn, customer, "SALMON-5KG")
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

        def token(page: str) -> str:
            match = re.search(r"name='form_token' value='([^']+)'", page)
            assert match
            return match.group(1)

        order = {
            "reference": "ORD-9",
            "customer_code": "HARBOUR",
            "sku": "SALMON-5K",
            "qty": "40",
            "carrier": "ColdHaul",
        }
        status, page = request("GET", "/orders")
        assert status == 200
        status, body = request("POST", "/orders", urlencode({**order, "form_token": token(page)}))
        assert status == 200
        assert "Create draft order" in body
        assert "value='ORD-9'" in body
        assert "value='HARBOUR'" in body
        assert "value='SALMON-5K'" in body
        assert "value='40'" in body
        assert "value='ColdHaul'" in body

        # Correcting the one field on the kept form creates the order.
        fixed = {**order, "sku": "SALMON-5KG", "form_token": token(body)}
        status, body = request("POST", "/orders", urlencode(fixed))
        assert status == 200
        assert "Draft order created" in body
    finally:
        server.shutdown()
