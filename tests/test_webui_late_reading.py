"""A late-entered out-of-band reading still raises its alert.

The operator writes down a reading hours after it was taken and keys
it in with its real ``recorded_at`` in the past. That reading is the
sensor's latest known evidence, so being entered late must not bury
it: it opens a temperature alert on the Today screen, and the
temperature proof for that period counts the out-of-band time.

The screen runs over real HTTP on an ephemeral 127.0.0.1 port
against a real database file, driven with the form posts a browser
would send.
"""

from __future__ import annotations

import http.client
import re
import sqlite3
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import pytest

import desk_day
from frostline import db as db_module
from frostline import webui
from helpers import seed_chamber, seed_sensor

UTC = timezone.utc


@pytest.fixture()
def site(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    db_path = tmp_path / "frostline.db"
    conn = db_module.connect(db_path)
    chamber = seed_chamber(conn)  # FZ-01, allowed -25 to -18 C
    seed_sensor(conn, chamber)  # S1
    conn.commit()
    conn.close()
    server = webui.make_server(str(db_path), port=0, actor="sam")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1]), db_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(port: int, method: str, path: str, body: str = "") -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    text = response.read().decode("utf-8")
    connection.close()
    return response.status, text


def _post(port: int, path: str, form: dict[str, str]) -> tuple[int, str]:
    status, home = _request(port, "GET", "/")
    assert status == 200
    match = re.search(r"name='form_token' value='([^']+)'", home)
    assert match, "screen forms must carry the form token"
    return _request(port, "POST", path, urlencode({"form_token": match.group(1), **form}))


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_late_out_of_band_reading_opens_alert_and_counts_in_proof(
    site: tuple[int, Path],
) -> None:
    port, db_path = site
    # Yesterday's readings, keyed in only now: an in-band reading,
    # then an hour later the room was at -10 C, well above the -18 C
    # ceiling. The warm reading is the sensor's latest known one.
    base = desk_day.now().replace(minute=0, second=0, microsecond=0)
    in_band_at = base - timedelta(hours=26)
    warm_at = base - timedelta(hours=25)

    status, body = _post(
        port,
        "/reading",
        {
            "sensor_code": "S1",
            "temp_c": "-20",
            "recorded_at": _stamp(in_band_at),
        },
    )
    assert status == 200
    assert "opened a temperature alert" not in body

    status, body = _post(
        port,
        "/reading",
        {
            "sensor_code": "S1",
            "temp_c": "-10",
            "recorded_at": _stamp(warm_at),
        },
    )
    assert status == 200
    assert "opened a temperature alert" in body

    # The alert is on Today, open, started when the warm reading was
    # taken (not when it was keyed in), waiting for a person.
    status, home = _request(port, "GET", "/")
    assert status == 200
    assert "Temperature alerts needing a person" in home
    assert "FZ-01" in home and "open" in home
    assert _stamp(warm_at) in home
    assert "still out of range" in home
    assert "I have seen this" in home

    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT status, started_at, peak_milli FROM excursions").fetchall()
    conn.close()
    assert rows == [("open", _stamp(warm_at), -10_000)]

    # The proof for that period counts it: two readings, one alert,
    # and only half the covered time in band (the in-band reading
    # covers an hour, the warm reading covers the next hour, the
    # rest of the four-hour window is honestly unknown).
    since = _stamp(in_band_at - timedelta(hours=1))
    until = _stamp(warm_at + timedelta(hours=2))
    status, proof = _request(
        port,
        "GET",
        f"/temperature-proof?chamber=FZ-01&since={since}&until={until}&max_gap_minutes=60",
    )
    assert status == 200
    assert "Readings in period" in proof and ">2<" in proof
    assert "Temperature alerts in this period" in proof
    assert "still out of range" in proof and "-10.0C (above)" in proof
    assert "Time in band" in proof and "50.00%" in proof
    assert _stamp(warm_at) in proof
