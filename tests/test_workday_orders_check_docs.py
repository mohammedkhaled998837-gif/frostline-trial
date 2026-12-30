"""README and the workday walkthrough must match the orders check.

The example orders file has three faults: a blank quantity, a ship
date typed day/month/year, and the ORD-4001 line pasted twice.  The
screen check therefore creates nothing, would create no order, and
reports three problems.  If either document still describes the old
two-fault outcome, an operator following the day cannot tell whether
the screen or the document is wrong.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from frostline import db as db_module
from frostline import webui_orders_import
from helpers import seed_customer, seed_product

ROOT = Path(__file__).resolve().parents[1]
CHECK_RESULT = "0 order(s) would be created as drafts, 0 skipped, 3 problem(s) found"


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


def test_screen_check_of_workday_orders_file(
    conn: sqlite3.Connection,
) -> None:
    text = (ROOT / "examples" / "workday" / "orders.csv").read_text(encoding="utf-8")
    body = webui_orders_import.handle_orders_import(conn, {"csv_text": text}, actor="sam")
    assert CHECK_RESULT in body
    assert "row 4: duplicate of row 2" in body
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_readme_and_workday_state_the_same_check_result() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    orders_step = _flat(readme.split("5. **Take orders", 1)[1].split("6. **Ship orders", 1)[0])
    assert CHECK_RESULT in orders_step
    assert "pasted twice" in orders_step

    workday = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    orders_section = _flat(workday.split("## 2. Take today's orders", 1)[1].split("## 3.", 1)[0])
    assert CHECK_RESULT in orders_section
    assert "would create 0 order(s)" in orders_section
    assert "would create 1 order(s)" not in orders_section
    assert "row 4: duplicate of row 2" in orders_section
    assert "two lines of 100 salmon" not in orders_section


def test_end_of_day_checklist_matches_draft_on_screen() -> None:
    workday = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    checklist = _flat(workday.split("## End of day checklist", 1)[1])
    assert "still draft with a reason" not in checklist
    assert "ORD-4002" in checklist
    assert "still draft" in checklist
