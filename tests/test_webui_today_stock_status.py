"""Today stock table: the last column is the lot status, named as such."""

from __future__ import annotations

from frostline import webui_pages


def test_today_stock_status_column_is_named_status() -> None:
    body = webui_pages.dashboard(
        chambers=[],
        excursions=[],
        stock=[
            {
                "customer_code": "HARBOUR",
                "sku": "SALMON-5KG",
                "lot_code": "LOT-2606",
                "expiry_date": "2027-06-30",
                "location_code": "A-01-1",
                "qty_units": 100,
                "reserved_units": 0,
                "lot_status": "available",
            }
        ],
        orders=[],
        sensors=[],
    )
    assert "<th>Status</th>" in body
    assert body.count("<th>Lot</th>") == 1
    assert "<td>available</td>" in body
