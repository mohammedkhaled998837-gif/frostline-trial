"""The order page's reserved-lots table is the picker's walk list.

Confirming ORD-4001 reserves earliest-expiry first (80 cases of the
March lot at A-01-2, then 20 of the June lot at A-01-1), but the
picker walks the aisle once: A-01-1 before A-01-2, as the command
line pick list already shows. Listing the screen table in reservation
order sends the picker past A-01-1 and back again.
"""

from __future__ import annotations

from frostline import webui_pages


def test_reserved_lots_listed_in_walk_order() -> None:
    order = {
        "reference": "ORD-4001",
        "customer_code": "HARBOUR",
        "status": "confirmed",
        "carrier": "ColdHaul",
        "tracking": "",
        "lines": [
            {
                "sku": "SALMON-5KG",
                "qty_ordered": 100,
                "qty_reserved": 100,
                "qty_picked": 0,
                "qty_short": 0,
                "allocations": [
                    {
                        "sku": "SALMON-5KG",
                        "lot_code": "LOT-2603",
                        "expiry_date": "2027-03-31",
                        "location_code": "A-01-2",
                        "chamber_code": "FZ-01",
                        "aisle": "A",
                        "rack": "01",
                        "level": "2",
                        "position": "",
                        "qty_units": 80,
                        "status": "reserved",
                    },
                    {
                        "sku": "SALMON-5KG",
                        "lot_code": "LOT-2606",
                        "expiry_date": "2027-06-30",
                        "location_code": "A-01-1",
                        "chamber_code": "FZ-01",
                        "aisle": "A",
                        "rack": "01",
                        "level": "1",
                        "position": "",
                        "qty_units": 20,
                        "status": "reserved",
                    },
                ],
            }
        ],
    }
    body = webui_pages.order_page(order=order)
    assert "walk order" in body
    assert body.index("A-01-1") < body.index("A-01-2")
