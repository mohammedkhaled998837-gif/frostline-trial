"""A refused alert resolve must keep the Today page to act on.

Step 2 of the working day: acknowledge the temperature alert, fix
the cause, and Resolve once the room is back in range. Pressing
Resolve too early landed on a bare Problem page -- the typed note
gone, no alert table, nothing to press -- so the operator hunted
back to Today and retyped the note before trying again.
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


def test_resolve_too_early_keeps_the_alert_and_note(tmp_path: Path) -> None:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn, "FZ-01")
    seed_sensor(conn, chamber, "FZ-01-S1")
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

        def post(path: str, form: dict[str, str]) -> tuple[int, str]:
            _, page = request("GET", "/")
            match = re.search(r"name='form_token' value='([^']+)'", page)
            assert match
            return request("POST", path, urlencode({**form, "form_token": match.group(1)}))

        status, body = post(
            "/reading",
            {
                "sensor_code": "FZ-01-S1",
                "temp_c": "-10.0",
                "recorded_at": "2026-12-29T08:00:00Z",
            },
        )
        assert status == 200
        assert "opened a temperature alert" in body

        status, body = post("/excursion/ack", {"excursion_id": "1", "note": "door left open"})
        assert status == 200
        assert "acknowledged by sam" in body

        # Resolving before the room is back in range is refused --
        # on the Today page, with the alert and the note still there.
        status, body = post("/excursion/resolve", {"excursion_id": "1", "note": "door closed"})
        assert status == 400
        assert "still ongoing" in body
        assert "Today in the cold store" in body
        assert "<button>Resolve</button>" in body
        assert "value='door closed'" in body

        # Once back in range, the kept note resolves the alert.
        status, body = post(
            "/reading",
            {
                "sensor_code": "FZ-01-S1",
                "temp_c": "-20.6",
                "recorded_at": "2026-12-29T09:00:00Z",
            },
        )
        assert status == 200
        status, body = post("/excursion/resolve", {"excursion_id": "1", "note": "door closed"})
        assert status == 200
        assert "resolved" in body
    finally:
        server.shutdown()
