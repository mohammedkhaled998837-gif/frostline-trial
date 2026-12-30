"""Workday receiving: applying good rows spends the authorization.

README step 3 checks the faulty delivery file, fixes it, then ticks
**Apply the good rows**. An operator who ticks the box on the faulty
file instead applies the one good row and spends authorization
AUTH-2606; the corrected file is then refused as already received
and the remaining goods are stranded with no remedy named. The
result must warn that the reference is spent while problems remain,
and the duplicate-authorization refusal must name the way forward.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from frostline import db as db_module
from frostline.errors import ConflictError
from frostline.inventory_common_ledger import require_unused_authorization
from frostline.webui_pages import import_page
from helpers import seed_customer


def test_partial_receiving_result_warns_reference_is_spent() -> None:
    page = import_page(
        entities=("stock",),
        summary={
            "entity": "stock",
            "entry_kind": "receiving",
            "authorization_number": "AUTH-2606",
            "applied": True,
            "created": 1,
            "updated": 0,
            "skipped": 0,
            "total_rows": 4,
            "errors": [{"line": 3, "error": "expiry_date must be a date", "guidance": "x"}],
            "warnings": [],
        },
    )
    assert "AUTH-2606" in page
    assert "can be received only once" in page
    assert "remaining" in page


def test_duplicate_authorization_refusal_names_the_remedy(tmp_path: Path) -> None:
    conn = db_module.connect(tmp_path / "frostline.db")
    customer = seed_customer(conn, "HARBOUR")
    conn.execute(
        "INSERT INTO receipts (customer_id, reference, status, created_at) "
        "VALUES (?, 'AUTH-2606', 'completed', '2026-12-29T00:00:00Z')",
        (customer,),
    )
    conn.commit()
    with pytest.raises(ConflictError) as raised:
        require_unused_authorization(conn, "AUTH-2606")
    message = str(raised.value)
    assert "already received" in message
    assert "remaining" in message
    assert "new authorization" in message
    conn.close()
