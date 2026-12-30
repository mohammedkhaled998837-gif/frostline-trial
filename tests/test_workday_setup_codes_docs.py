"""Workday setup step names the codes the day's files depend on.

The delivery and orders files reference locations A-01-1/A-01-2,
customer HARBOUR, and SKUs SALMON-5KG/PEAS-10KG, and the invoice due
date depends on the customer's days to pay. The setup step named
none of these, so an operator inventing their own codes during setup
met unknown-location and unknown-SKU refusals at import time.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

VALUES = ("A-01-1", "A-01-2", "HARBOUR", "30", "SALMON-5KG", "PEAS-10KG", "case", "frozen")


def test_readme_setup_names_day_codes() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    setup = readme.split("1. **First day only", 1)[1].split("2. **Morning", 1)[0]
    for value in VALUES:
        assert value in setup, value


def test_workday_setup_names_day_codes() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    setup = walkthrough.split("### First day only", 1)[1].split("A refused form", 1)[0]
    for value in VALUES:
        assert value in setup, value
