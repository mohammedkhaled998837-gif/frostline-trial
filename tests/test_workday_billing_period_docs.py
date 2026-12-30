"""Workday preview step names this day's billing period.

The Billing preview form starts with blank period dates and refuses
to preview without them, but the working day only said to pick the
customer and period; the dates appeared only in a command-line
equivalent. An operator following the screen day had to invent the
very period the storage charge and invoice total depend on. The
period runs through today, because an invoice is only for a
finished period and today is not finished yet.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_invoice_step_names_day_billing_period() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    invoice = readme.split("8. **Preview the invoice", 1)[1].split("9. **Close", 1)[0]
    assert "2026-12-01" in invoice
    assert "2026-12-29" in invoice


def test_workday_invoice_step_names_day_billing_period() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    invoice = walkthrough.split("## 5. Preview the period; invoice tomorrow", 1)[1].split(
        "The command equivalents", 1
    )[0]
    assert "2026-12-01" in invoice
    assert "2026-12-29" in invoice
