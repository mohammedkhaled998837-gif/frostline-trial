"""The morning reading confirmation must say what was recorded.

Step 2 of the working day records -20.6 on FZ-01-S1 and the operator
needs to see, in plain words, that this reading is inside the room's
allowed band before receiving goods into it. "Reading recorded
(excursion: none)" names neither the value nor the sensor and leaves
the operator to guess what an excursion is.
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


def test_reading_confirmation_names_value_sensor_and_band(tmp_path: Path) -> None:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn)
    seed_sensor(conn, chamber, code="FZ-01-S1")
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

        status, home = request("GET", "/")
        assert status == 200
        match = re.search(r"name='form_token' value='([^']+)'", home)
        assert match
        status, body = request(
            "POST",
            "/reading",
            urlencode(
                {
                    "form_token": match.group(1),
                    "sensor_code": "FZ-01-S1",
                    "temp_c": "-20.6",
                    "recorded_at": "2026-12-28T07:00:00Z",
                }
            ),
        )
        assert status == 200
        assert "-20.6" in body
        assert "FZ-01-S1" in body
        assert "inside the allowed range" in body
        assert "excursion:" not in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
