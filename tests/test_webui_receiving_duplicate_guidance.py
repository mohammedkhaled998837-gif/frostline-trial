"""Receiving check guidance must match where the repeat actually is.

The workday delivery file repeats a row inside the file itself;
nothing from it is recorded yet. Guidance saying the row repeats
something already recorded sends the operator hunting the warehouse
for a delivery that never landed, instead of deleting the repeated
line as the README day says. A row that really does repeat a
recorded one keeps the already-recorded guidance.
"""

from __future__ import annotations

from frostline import webui

DUPLICATE_IN_FILE = (
    "duplicate stock row: lot LOT-2606 at A-01-1 repeats row 2 exactly; "
    "importing both would double-count the quantity, so remove the "
    "repeated row"
)


def test_duplicate_inside_file_says_delete_the_repeated_line() -> None:
    guidance = webui._guidance(DUPLICATE_IN_FILE)
    assert "delete the repeated line" in guidance.lower()
    assert "nothing is recorded yet" in guidance.lower()
    assert "already recorded" not in guidance.lower()


def test_already_recorded_row_keeps_its_guidance() -> None:
    guidance = webui._guidance("location A-01-1 already exists in another chamber")
    assert "already recorded" in guidance.lower()
