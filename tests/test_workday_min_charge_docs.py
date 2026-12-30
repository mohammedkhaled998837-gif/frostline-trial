"""The working day names the required minimum-charge field.

The setup price-list form refuses a blank minimum charge, but the
README day only mentioned rates and tax, so an operator following it
literally stopped at an unexplained required box. The day and the
form labels must say where the value comes from and that this day's
contract has none, entered as 0.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from frostline import webui_setup

ROOT = Path(__file__).resolve().parent.parent


def test_readme_day_names_minimum_charge() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "minimum charge" in readme.lower()


def test_workday_walkthrough_names_minimum_charge() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    assert "minimum charge" in walkthrough.lower()


def test_setup_price_list_label_guides_minimum_charge(
    conn: sqlite3.Connection,
) -> None:
    body = webui_setup.setup_page(conn)
    assert "0 if the contract has none" in body
