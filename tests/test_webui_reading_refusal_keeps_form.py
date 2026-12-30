"""A refused morning reading must keep the form to correct.

Step 2 of the working day records the morning temperature on the
Today page. Typing it the way many thermometers print it (-20,6)
landed on a bare Problem page saying "correct the form" with no
form on it, so the operator hunted back to Today and retyped the
sensor, temperature, and time before fixing one character.
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

from frostline import db as db_module
from frostline import webui
from helpers import seed_chamber, seed_sensor


def test_reading_refusal_keeps_the_typed_form(tmp_path: Path) -> None:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn, "FZ-01")
    seed_sensor(conn, chamber, code="FZ-01-S1")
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

        status, page = request("GET", "/")
        assert status == 200
        match = re.search(r"name='form_token' value='([^']+)'", page)
        assert match
        token = match.group(1)

        status, body = request(
            "POST",
            "/reading",
            urlencode(
                {
                    "form_token": token,
                    "sensor_code": "FZ-01-S1",
                    "temp_c": "-20,6",
                    "recorded_at": "2026-12-28T07:00:00Z",
                }
            ),
        )
        assert status == 200
        assert "Nothing was recorded" in body
        assert "Record reading" in body
        assert "value='-20,6'" in body
        assert "value='2026-12-28T07:00:00Z'" in body
        assert "<option value='FZ-01-S1' selected>" in body
    finally:
        server.shutdown()
        server.server_close()
