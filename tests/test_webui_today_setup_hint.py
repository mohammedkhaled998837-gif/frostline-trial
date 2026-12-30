"""The Today page's first-run hint must not strand the second location.

The documented day needs two storage locations and two products, so
the hint that sends a new operator to Set up has to say to add every
location and product, not one of each.
"""

from __future__ import annotations

from frostline import webui_pages


def test_today_hint_says_every_location_and_product() -> None:
    body = webui_pages.dashboard(chambers=[], excursions=[], stock=[], orders=[], sensors=[])
    assert "every storage location" in body
    assert "every product" in body
    assert "a location, a customer, a product" not in body
