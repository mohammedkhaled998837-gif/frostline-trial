"""One Receive press is all or nothing.

The typed-delivery form books, arrives, starts, receives, and
completes in a single submit. If the receive step refuses -- the
lot already exists with a different expiry date, or the putaway
place is not found -- the earlier steps must not stay booked:
the delivery number would be spent and the corrected form could
not be sent again under it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui
from frostline.errors import FrostlineError
from helpers import seed_chamber, seed_customer, seed_location, seed_product


def _seeded(tmp_path: Path) -> sqlite3.Connection:
    conn = db_module.connect(tmp_path / "frostline.db")
    chamber = seed_chamber(conn, "FZ-01")
    seed_location(conn, chamber, "A-01-1")
    customer = seed_customer(conn, "HARBOUR")
    seed_product(conn, customer, "SALMON-5KG")
    conn.commit()
    return conn


def _form(**overrides: str) -> dict[str, str]:
    form = {
        "reference": "DEL-2",
        "customer_code": "HARBOUR",
        "sku": "SALMON-5KG",
        "lot_code": "LOT-1",
        "expiry_date": "2027-06-30",
        "expected_qty": "25",
        "qty": "25",
        "damaged_qty": "0",
        "damage_reason": "",
        "location_code": "A-01-1",
        "dock_door": "3",
    }
    form.update(overrides)
    return form


def _stock_units(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(SUM(qty_units), 0) AS n FROM stock").fetchone()
    return int(row["n"])


def _receipt_count(conn: sqlite3.Connection, reference: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM receipts WHERE reference = ?", (reference,)
    ).fetchone()
    return int(row["n"])


def test_lot_expiry_refusal_spends_no_delivery_number(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    # First delivery puts 40 units of LOT-1 (expiry 2027-06-30) away.
    webui._receive(
        conn,
        _form(reference="DEL-1", expected_qty="40", qty="40"),
        "sam",
    )
    assert _stock_units(conn) == 40

    # Same lot, different expiry date: the receive step refuses.
    with pytest.raises(FrostlineError, match="already exists with expiry"):
        webui._receive(conn, _form(expiry_date="2027-07-31"), "sam")
    # Nothing of DEL-2 stayed booked and no units moved.
    assert _receipt_count(conn, "DEL-2") == 0
    assert _stock_units(conn) == 40

    # The corrected form under the same number enters first try:
    # 40 already stored + 25 corrected = 65 units.
    message = webui._receive(conn, _form(), "sam")
    assert "DEL-2" in message
    assert _receipt_count(conn, "DEL-2") == 1
    assert _stock_units(conn) == 65
    conn.close()


def test_damaged_units_refusal_spends_no_delivery_number(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    # 20 good + 5 damaged = 25 expected, but the putaway place is
    # not found: neither the good nor the damaged units may count.
    form = _form(
        reference="DEL-4",
        qty="20",
        damaged_qty="5",
        damage_reason="crushed corner",
        location_code="Z-99-9",
    )
    with pytest.raises(FrostlineError, match="not found"):
        webui._receive(conn, form, "sam")
    assert _receipt_count(conn, "DEL-4") == 0
    assert _stock_units(conn) == 0
    row = conn.execute("SELECT COALESCE(SUM(damaged_qty), 0) AS n FROM receipt_lines").fetchone()
    assert int(row["n"]) == 0

    # Corrected place, same number, first try: 20 good put away,
    # 5 damaged counted separately, 25 in total.
    form["location_code"] = "A-01-1"
    message = webui._receive(conn, form, "sam")
    assert "DEL-4" in message
    assert _receipt_count(conn, "DEL-4") == 1
    assert _stock_units(conn) == 20
    row = conn.execute(
        "SELECT damaged_qty FROM receipt_lines rl "
        "JOIN receipts r ON r.id = rl.receipt_id WHERE r.reference = 'DEL-4'"
    ).fetchone()
    assert int(row["damaged_qty"]) == 5
    conn.close()


def test_damaged_without_reason_spends_no_delivery_number(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    form = _form(reference="DEL-5", qty="20", damaged_qty="5", damage_reason="")
    with pytest.raises(FrostlineError, match="damage reason"):
        webui._receive(conn, form, "sam")
    assert _receipt_count(conn, "DEL-5") == 0
    assert _stock_units(conn) == 0

    form["damage_reason"] = "crushed corner"
    message = webui._receive(conn, form, "sam")
    assert "DEL-5" in message
    assert _stock_units(conn) == 20
    conn.close()


def test_unknown_place_refusal_spends_no_delivery_number(tmp_path: Path) -> None:
    conn = _seeded(tmp_path)
    with pytest.raises(FrostlineError, match="not found"):
        webui._receive(
            conn,
            _form(reference="DEL-3", location_code="Z-99-9"),
            "sam",
        )
    assert _receipt_count(conn, "DEL-3") == 0
    assert _stock_units(conn) == 0

    message = webui._receive(conn, _form(reference="DEL-3"), "sam")
    assert "DEL-3" in message
    assert _receipt_count(conn, "DEL-3") == 1
    assert _stock_units(conn) == 25
    conn.close()
