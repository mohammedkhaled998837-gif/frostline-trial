"""The workday pick list is shown in warehouse-walk order."""

from pathlib import Path


def test_workday_pick_list_matches_walk_order() -> None:
    text = (Path(__file__).parents[1] / "docs" / "workday.md").read_text(encoding="utf-8")
    june = "2      FZ-01    A-01-1    SALMON-5KG  LOT-2606  2027-06-30  20"
    march = "1      FZ-01    A-01-2    SALMON-5KG  LOT-2603  2027-03-31  80"
    assert june in text
    assert march in text
    assert text.index(june) < text.index(march)
    assert "warehouse-walk order" in text
    assert text.index("frostline order pick ORD-4001 2") < text.index(
        "frostline order pick ORD-4001 1"
    )
