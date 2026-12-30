"""Workday receiving step: the stated entry kind is named in the day.

A stock import must state what the file is (a receiving under its
authorization number, or opening balance) and the example delivery
files must carry only columns the importer accepts. An operator
following the README day alone otherwise stops at the receiving
check with a header refusal and no named entry kind to choose.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_day_names_receiving_entry_kind() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    day = readme.split("## A full working day", 1)[1].split("## Features", 1)[0]
    assert "Entry kind" in day
    assert "AUTH-2606" in day


def test_workday_walkthrough_names_receiving_entry_kind() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    receiving = walkthrough.split("## 1. Receive the morning delivery", 1)[1].split(
        "## 2. Take today's orders", 1
    )[0]
    assert "Entry kind" in receiving
    assert "--entry-kind receiving" in receiving
    assert "AUTH-2606" in receiving


def test_day_states_allowed_chamber_kinds() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    day = readme.split("## A full working day", 1)[1].split("## Features", 1)[0]
    assert "allowed chamber kinds" in day
    products = (ROOT / "examples" / "workday" / "products.csv").read_text(encoding="utf-8")
    assert "allowed_chamber_kinds" in products.splitlines()[0]
    setup = (ROOT / "src" / "frostline" / "webui_setup.py").read_text(encoding="utf-8")
    assert "allowed_chamber_kinds" in setup


def test_example_receiving_files_use_accepted_columns() -> None:
    for name in ("receiving.csv", "receiving-fixed.csv"):
        text = (ROOT / "examples" / "workday" / name).read_text(encoding="utf-8")
        header = text.splitlines()[0]
        assert header == "customer_code,sku,lot_code,location_code,qty_units,expiry_date"
