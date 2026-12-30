"""Workday close step: backup named where it lives on the screen.

The README day ends with "back up the single database file" and its
screen tour never mentions the **Payments** page, which is where the
backup form actually is. An operator following the day from the
README alone stops at closing time not knowing where to press.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_day_names_payments_backup() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    day = readme.split("## A full working day", 1)[1].split("## Features", 1)[0]
    assert "**Payments**" in day
    assert "Create backup" in day


def test_workday_checklist_names_payments_backup() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    checklist = walkthrough.split("## End of day checklist", 1)[1]
    assert "**Payments**" in checklist
    assert "Create backup" in checklist
