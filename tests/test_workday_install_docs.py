"""Workday start: installing Frostline named before the start command.

The README day opens with ``frostline --db frostline.db --actor sam
web``, but installing the ``frostline`` command is only explained in
an Install section hundreds of lines later. On a machine where
Frostline was never installed, the operator's very first step fails
with "command not found" and the day never starts.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_day_installs_before_starting() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    day = readme.split("## A full working day", 1)[1].split("## Features", 1)[0]
    assert "pip install ." in day
    assert day.index("pip install .") < day.index("frostline --db")


def test_workday_opening_installs_before_starting() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    opening = walkthrough.split("## 0. Open the screen", 1)[1].split("## 1.", 1)[0]
    assert "pip install ." in opening
    assert opening.index("pip install .") < opening.index("frostline --db")
