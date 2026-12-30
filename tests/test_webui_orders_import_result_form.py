"""Workday orders: the check result must leave the form ready to retry.

README step 5 checks the faulty orders file, fixes it, checks again,
then ticks **Create the good orders as drafts**. The result used to
render below the whole upload form, so the reloaded page opened on
the same form with no visible outcome. It also cleared **Skip orders
that already exist**, forcing the operator to remember and restate
that choice before retrying a half-applied file. The result now
comes first and the skip choice stays ticked, while creating drafts
still requires a fresh deliberate tick.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui_orders_import
from helpers import seed_customer, seed_product

FAULTY_ORDERS = (
    "reference,customer_code,sku,qty,requested_ship_at,carrier,note\n"
    "ORD-4001,HARBOUR,SALMON-5KG,100,2026-12-29T14:00:00Z,ColdHaul,\n"
    "ORD-4002,HARBOUR,PEAS-10KG,,29/12/2026,ColdHaul,\n"
)


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db_module.connect(tmp_path / "frostline.db")
    customer = seed_customer(connection, "HARBOUR")
    seed_product(connection, customer, "SALMON-5KG")
    seed_product(connection, customer, "PEAS-10KG")
    try:
        yield connection
    finally:
        connection.close()


def test_check_result_shows_first_and_keeps_skip_choice(
    conn: sqlite3.Connection,
) -> None:
    body = webui_orders_import.handle_orders_import(
        conn,
        {"csv_text": FAULTY_ORDERS, "skip_duplicates": "1"},
        actor="sam",
    )

    assert "Check only: nothing was created" in body
    assert body.index("<h2>Result</h2>") < body.index("action='/orders/import'")
    assert "name='skip_duplicates' value='1' checked" in body
    assert "name='apply' value='1' checked" not in body
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
