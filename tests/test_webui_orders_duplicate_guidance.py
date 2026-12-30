"""Workday orders check: repeated-line guidance must name the real fix.

The faulty ``orders.csv`` repeats the ORD-4001 line inside the file.
The check's "How to fix it" column said the reference was already
recorded and suggested ticking "skip orders that already exist" --
but nothing is recorded yet and ticking skip changes nothing, so the
operator follows the guidance and meets the same problem again. The
fix is deleting the repeated line, as the README day says.
"""

from __future__ import annotations

from frostline.webui_orders_import import guidance


def test_repeated_line_guidance_says_delete_the_repeat() -> None:
    hint = guidance(
        "row 4: duplicate of row 2; the same order line appears twice and would double the quantity"
    )
    assert "delete the repeated line" in hint.lower()
    assert "already recorded" not in hint.lower()
    assert "skip" not in hint.lower()


def test_existing_order_guidance_still_offers_skip() -> None:
    hint = guidance("order reference ORD-4001 already exists")
    assert "already recorded" in hint.lower()
    assert "skip" in hint.lower()
