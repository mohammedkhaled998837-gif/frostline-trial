"""Workday setup: required location/product values are named in README."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_readme_setup_names_location_type_and_product_names() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    setup = _flat(readme.split("1. **First day only", 1)[1].split("2. **Morning check", 1)[0])
    assert "`pallet`" in setup
    assert "Salmon fillets 5 kg" in setup
    assert "Frozen peas 10 kg" in setup


def test_walkthrough_setup_names_location_type_and_product_names() -> None:
    walkthrough = (ROOT / "docs" / "workday.md").read_text(encoding="utf-8")
    setup = _flat(walkthrough.split("### First day only", 1)[1].split("A refused form", 1)[0])
    assert "`pallet`" in setup
    assert "Salmon fillets 5 kg" in setup
    assert "Frozen peas 10 kg" in setup
