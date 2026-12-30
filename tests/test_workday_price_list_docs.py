"""Workday setup price-list step names this day's contract values.

The setup checklist's sixth form requires a price-list name, customer,
effective-from date, four prices, minimum charge, and tax, but the
working day only named the minimum charge there; the rates appeared
much later in a command-line equivalent. An operator following the
screen day had to invent the very prices the invoice total depends on.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_setup_names_day_price_list_values() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    setup = readme.split("1. **First day only", 1)[1].split("2. **Morning", 1)[0]
    for value in ("Harbour 2026", "2026-12-01", "0.10", "0.50", "0.30", "5.00", "10%"):
        assert value in setup


def test_workday_setup_names_day_price_list_values() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    setup = walkthrough.split("6. **Price list**", 1)[1].split("A refused form", 1)[0]
    for value in ("Harbour 2026", "HARBOUR", "2026-12-01", "0.10", "0.50", "0.30", "5.00"):
        assert value in setup
