"""Workday ship step names the order, carrier, and tracking.

Step 5 leaves two draft orders on the Orders page, but step 6 only
said "Open the order" and to type the carrier and tracking number
the driver gives you. An operator following the README day alone
could open ORD-4002 instead of ORD-4001 and ship the wrong order,
and had no named carrier or tracking value for this day; both
appeared only in the walkthrough.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_ship_step_names_day_order_carrier_and_tracking() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    ship = readme.split("6. **Ship orders", 1)[1].split("7. **Prove", 1)[0]
    assert "ORD-4001" in ship
    assert "ColdHaul" in ship
    assert "CH-5520" in ship
