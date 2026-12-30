"""The working day must name every required Temperature proof field.

The screen requires the site's longest-gap policy before it shows
evidence; it is never guessed.  If the README day omits that field,
an operator following it step by step stops at an unexplained
required box and cannot reproduce the day's coverage figure.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_workday_names_the_required_longest_gap() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    workday = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")

    assert "longest gap between readings that still counts" in readme
    assert "60" in readme.split("Prove the temperature", 1)[1].split("Invoice", 1)[0]
    assert "longest gap between readings that still counts" in workday
    assert "--max-gap-minutes 60" in workday
