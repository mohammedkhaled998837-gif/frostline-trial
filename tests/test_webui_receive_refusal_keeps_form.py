"""A refused typed delivery must keep the form to correct.

Step 3 of the working day can type a single delivery into Receive
goods instead of importing the file. Counting more good units than
the paperwork expected landed on a bare Problem page -- although
the Receive goods page itself promises "you will see the reason and
can correct the form" -- so the operator hunted back and retyped
the whole delivery before fixing the one field that was wrong.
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


def test_receive_refusal_keeps_the_typed_form(tmp_path: Path) -> None:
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

        delivery = {
            "reference": "DEL-9",
            "customer_code": "HARBOUR",
            "sku": "SALMON-5KG",
            "lot_code": "LOT-9",
            "expiry_date": "2027-06-30",
            "expected_qty": "100",
            "qty": "120",
            "damaged_qty": "0",
            "damage_reason": "",
            "location_code": "A-01-1",
            "dock_door": "3",
        }
        status, page = request("GET", "/receive")
        assert status == 200
        status, body = request(
            "POST",
            "/receive",
            urlencode({**delivery, "form_token": token(page)}),
        )
        assert status == 200
        assert "more than the 100 expected" in body
        assert "Receive this delivery" in body
        assert "value='DEL-9'" in body
        assert "value='SALMON-5KG'" in body
        assert "value='LOT-9'" in body
        assert "value='2027-06-30'" in body
        assert "value='100'" in body
        assert "value='120'" in body
        assert "value='A-01-1'" in body
        assert "value='3'" in body

        # Correcting the one wrong field on the kept form receives it.
        delivery["expected_qty"] = "120"
        status, body = request(
            "POST",
            "/receive",
            urlencode({**delivery, "form_token": token(body)}),
        )
        assert status == 200
        assert "DEL-9" in body
        assert "more than" not in body
    finally:
        server.shutdown()
        server.server_close()
