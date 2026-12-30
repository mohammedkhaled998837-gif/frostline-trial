"""Deep boundary tests for purchasing (round 13).

Pins purchase-order variance states at the exact cover point,
every three-way-match status and its precedence, payables aging
bucket edges, and payment/invoice amount boundaries.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from frostline import purchasing
from frostline.errors import ConflictError, StateError, ValidationError
from frostline.purchasing_schema import apply_purchasing_schema


@pytest.fixture()
def pconn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    apply_purchasing_schema(conn)
    purchasing.create_supplier(conn, code="FILM-CO", name="Film Co", payment_terms_days=45)
    purchasing.create_supplier(conn, code="GLOVE-CO", name="Glove Co", payment_terms_days=0)
    yield conn


def approved(
    conn: sqlite3.Connection,
    lines: list[dict[str, object]] | None = None,
    *,
    supplier: str = "FILM-CO",
) -> str:
    order = purchasing.create_purchase_order(
        conn,
        supplier_code=supplier,
        lines=lines or [{"item_code": "FILM", "qty": 100, "unit_cents": 250}],
    )
    purchasing.approve_purchase_order(conn, order["number"])
    return str(order["number"])


def receive(conn: sqlite3.Connection, number: str, *entries: tuple[int, int, int]) -> dict:
    return purchasing.receive_purchase_order(
        conn,
        number,
        lines=[
            {"line_no": line_no, "qty_received": got, "qty_rejected": rejected}
            for line_no, got, rejected in entries
        ],
        at="2026-12-20T08:00:00Z",
    )


def invoice(
    conn: sqlite3.Connection,
    number: str,
    lines: list[dict[str, object]],
    *,
    ref: str = "INV-1",
    supplier: str = "FILM-CO",
    issued: str = "2026-12-28",
    due: str | None = None,
) -> dict:
    kwargs: dict[str, object] = {}
    if due is not None:
        kwargs["due_at"] = due
    return purchasing.record_supplier_invoice(
        conn,
        supplier_code=supplier,
        invoice_number=ref,
        purchase_order_number=number,
        lines=lines,
        issued_at=issued,
        **kwargs,  # type: ignore[arg-type]
    )


def match_line(conn: sqlite3.Connection, number: str, line_no: int = 1) -> dict:
    match = purchasing.three_way_match(conn, purchase_order_number=number)
    return {row["line_no"]: row for row in match["lines"]}[line_no]


# -- purchase-order variance states ------------------------------------


def test_receive_exact_cover_closes_order(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    result = receive(pconn, number, (1, 99, 0))
    assert result["status"] == "partially_received"
    assert result["lines"][0]["qty_outstanding"] == 1
    assert result["lines"][0]["qty_over"] == 0
    result = receive(pconn, number, (1, 1, 0))
    assert result["status"] == "received"
    assert result["lines"][0]["qty_outstanding"] == 0
    assert result["lines"][0]["qty_over"] == 0
    # A received order takes no further deliveries.
    with pytest.raises(StateError, match="only approved"):
        receive(pconn, number, (1, 1, 0))


def test_rejected_units_never_cover_the_order(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    result = receive(pconn, number, (1, 0, 100))
    assert result["status"] == "partially_received"
    assert result["lines"][0]["qty_outstanding"] == 100
    assert result["lines"][0]["qty_rejected"] == 100
    result = receive(pconn, number, (1, 100, 0))
    assert result["status"] == "received"
    assert result["lines"][0]["qty_rejected"] == 100


def test_over_receipt_by_one_is_variance_not_refusal(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    result = receive(pconn, number, (1, 101, 0))
    assert result["status"] == "received"
    assert result["lines"][0]["qty_over"] == 1
    assert result["lines"][0]["qty_outstanding"] == 0


def test_every_line_must_be_covered(pconn: sqlite3.Connection) -> None:
    number = approved(
        pconn,
        [
            {"item_code": "FILM", "qty": 10, "unit_cents": 100},
            {"item_code": "GLOVES", "qty": 10, "unit_cents": 100},
        ],
    )
    result = receive(pconn, number, (1, 25, 0))
    assert result["status"] == "partially_received"  # line 2 untouched
    result = receive(pconn, number, (2, 9, 5))
    assert result["status"] == "partially_received"
    result = receive(pconn, number, (2, 1, 0))
    assert result["status"] == "received"
    assert result["lines"][0]["qty_over"] == 15


def test_cancel_after_rejected_only_delivery_refused(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 0, 1))
    with pytest.raises(StateError):
        purchasing.cancel_purchase_order(pconn, number)


def test_line_numbers_never_reused(pconn: sqlite3.Connection) -> None:
    order = purchasing.create_purchase_order(
        pconn,
        supplier_code="FILM-CO",
        lines=[{"item_code": "A", "qty": 1, "unit_cents": 1}],
    )
    purchasing.add_order_line(pconn, order["number"], item_code="B", qty=1, unit_cents=1)
    purchasing.remove_order_line(pconn, order["number"], 2)
    order = purchasing.add_order_line(pconn, order["number"], item_code="C", qty=1, unit_cents=1)
    assert [line["line_no"] for line in order["lines"]] == [1, 3]


def test_free_lines_and_zero_terms(pconn: sqlite3.Connection) -> None:
    number = approved(
        pconn, [{"item_code": "SAMPLES", "qty": 5, "unit_cents": 0}], supplier="GLOVE-CO"
    )
    result = invoice(
        pconn,
        number,
        [{"line_no": 1, "qty": 5, "unit_cents": 0}],
        supplier="GLOVE-CO",
        issued="2026-12-28",
    )
    # Zero-day terms: due on the issue date itself.
    assert result["due_at"] == "2026-12-28"
    assert result["total_cents"] == 0
    assert result["status"] == "paid"  # nothing outstanding
    assert result["outstanding_cents"] == 0
    aging = purchasing.payables_aging(pconn, as_of="2027-06-01")
    assert aging["open_invoices"] == 0
    assert aging["total_cents"] == 0


# -- three-way match statuses ------------------------------------------


def test_match_matched_exactly(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 100, 0))
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 250}])
    row = match_line(pconn, number)
    assert row["status"] == "matched"
    assert row["price_variance_cents"] == 0
    match = purchasing.three_way_match(pconn, purchase_order_number=number)
    assert match["variance_count"] == 0
    assert match["ordered_cents"] == match["received_cents"] == match["invoiced_cents"]


def test_match_awaiting_invoice_and_short_received(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 100, 0))
    assert match_line(pconn, number)["status"] == "awaiting_invoice"
    invoice(pconn, number, [{"line_no": 1, "qty": 99, "unit_cents": 250}])
    assert match_line(pconn, number)["status"] == "awaiting_invoice"
    invoice(pconn, number, [{"line_no": 1, "qty": 1, "unit_cents": 250}], ref="INV-2")
    assert match_line(pconn, number)["status"] == "matched"

    short = approved(pconn)
    receive(pconn, short, (1, 40, 0))
    assert match_line(pconn, short)["status"] == "short_received"
    invoice(pconn, short, [{"line_no": 1, "qty": 40, "unit_cents": 250}], ref="INV-3")
    assert match_line(pconn, short)["status"] == "short_received"


def test_match_over_received_and_precedence(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 110, 0))
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 250}])
    assert match_line(pconn, number)["status"] == "over_received"
    # Invoicing beyond receipts outranks over-receipt.
    invoice(pconn, number, [{"line_no": 1, "qty": 11, "unit_cents": 250}], ref="INV-2")
    row = match_line(pconn, number)
    assert row["qty_invoiced"] == 111
    assert row["status"] == "invoiced_over_received"


def test_match_price_variance_signs(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 100, 0))
    # Billed one cent per unit under the order price: negative variance.
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 249}])
    row = match_line(pconn, number)
    assert row["status"] == "price_variance"
    assert row["price_variance_cents"] == -100
    # A second invoice at one cent over nets the variance to zero.
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 251}], ref="INV-2")
    row = match_line(pconn, number)
    assert row["price_variance_cents"] == 0
    assert row["status"] == "invoiced_over_received"  # 200 billed, 100 received


def test_match_variances_only_filter(pconn: sqlite3.Connection) -> None:
    number = approved(
        pconn,
        [
            {"item_code": "FILM", "qty": 10, "unit_cents": 100},
            {"item_code": "GLOVES", "qty": 10, "unit_cents": 100},
        ],
    )
    receive(pconn, number, (1, 10, 0), (2, 10, 0))
    invoice(
        pconn,
        number,
        [
            {"line_no": 1, "qty": 10, "unit_cents": 100},
            {"line_no": 2, "qty": 10, "unit_cents": 101},
        ],
    )
    match = purchasing.three_way_match(pconn, purchase_order_number=number, variances_only=True)
    assert [row["line_no"] for row in match["lines"]] == [2]
    assert match["line_count"] == 1
    assert match["variance_count"] == 1


def test_match_unmatched_charges_follow_the_filter(pconn: sqlite3.Connection) -> None:
    film = approved(pconn)
    glove = approved(
        pconn, [{"item_code": "GLOVES", "qty": 10, "unit_cents": 100}], supplier="GLOVE-CO"
    )
    invoice(pconn, film, [{"line_no": None, "qty": 1, "unit_cents": 700, "description": "freight"}])
    invoice(
        pconn,
        glove,
        [{"line_no": None, "qty": 1, "unit_cents": 300, "description": "freight"}],
        supplier="GLOVE-CO",
    )
    by_order = purchasing.three_way_match(pconn, purchase_order_number=film)
    assert by_order["unmatched_charges_cents"] == 700
    assert by_order["unmatched_charge_lines"] == 1
    by_supplier = purchasing.three_way_match(pconn, supplier_code="GLOVE-CO")
    assert by_supplier["unmatched_charges_cents"] == 300
    everything = purchasing.three_way_match(pconn)
    assert everything["unmatched_charges_cents"] == 1000
    assert everything["unmatched_charge_lines"] == 2


def test_match_rejected_qty_reported_not_received(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 90, 10))
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 250}])
    row = match_line(pconn, number)
    assert row["qty_received"] == 90
    assert row["qty_rejected"] == 10
    assert row["status"] == "invoiced_over_received"


# -- payables aging bucket edges ---------------------------------------


def test_aging_bucket_edges(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    as_of = date(2027, 1, 15)
    # (days overdue, cents) — one invoice per bucket edge.
    cases = [
        (-1, 100),  # due tomorrow: current
        (0, 200),  # due today: current
        (1, 400),
        (30, 800),
        (31, 1_600),
        (60, 3_200),
        (61, 6_400),
        (90, 12_800),
        (91, 25_600),
    ]
    for index, (overdue, cents) in enumerate(cases):
        due = (as_of - timedelta(days=overdue)).isoformat()
        invoice(
            pconn,
            number,
            [{"line_no": None, "qty": 1, "unit_cents": cents}],
            ref=f"INV-{index}",
            issued="2026-01-01",
            due=due,
        )
    aging = purchasing.payables_aging(pconn, as_of=as_of.isoformat())
    assert aging["current"] == 300
    assert aging["days_1_30"] == 1_200
    assert aging["days_31_60"] == 4_800
    assert aging["days_61_90"] == 19_200
    assert aging["days_90_plus"] == 25_600
    assert aging["total_cents"] == 51_100
    assert aging["open_invoices"] == 9
    supplier = aging["suppliers"][0]
    assert supplier["total_cents"] == aging["total_cents"]
    assert supplier["open_invoices"] == 9


def test_aging_partial_payment_moves_balance_not_bucket(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    invoice(
        pconn,
        number,
        [{"line_no": None, "qty": 1, "unit_cents": 10_000}],
        issued="2026-01-01",
        due="2026-12-16",
    )
    purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=9_999)
    aging = purchasing.payables_aging(pconn, as_of="2027-01-15")
    assert aging["days_1_30"] == 1
    assert aging["total_cents"] == 1
    purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=1)
    aging = purchasing.payables_aging(pconn, as_of="2027-01-15")
    assert aging["total_cents"] == 0
    assert aging["suppliers"] == []


def test_aging_groups_by_supplier_sorted(pconn: sqlite3.Connection) -> None:
    film = approved(pconn)
    glove = approved(
        pconn, [{"item_code": "GLOVES", "qty": 10, "unit_cents": 100}], supplier="GLOVE-CO"
    )
    invoice(pconn, film, [{"line_no": None, "qty": 1, "unit_cents": 500}], due="2027-01-01")
    invoice(
        pconn,
        glove,
        [{"line_no": None, "qty": 1, "unit_cents": 900}],
        supplier="GLOVE-CO",
        issued="2026-10-01",
        due="2026-11-01",
    )
    aging = purchasing.payables_aging(pconn, as_of="2027-01-15")
    assert [s["supplier_code"] for s in aging["suppliers"]] == ["FILM-CO", "GLOVE-CO"]
    assert aging["suppliers"][0]["days_1_30"] == 500
    assert aging["suppliers"][1]["days_61_90"] == 900


# -- payment and invoice boundaries ------------------------------------


def test_payment_exactly_outstanding_and_one_cent_over(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    invoice(pconn, number, [{"line_no": 1, "qty": 4, "unit_cents": 250}])
    with pytest.raises(ConflictError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=1_001)
    with pytest.raises(ValidationError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=0)
    with pytest.raises(ValidationError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=-5)
    paid = purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=1_000)
    assert paid["status"] == "paid"
    with pytest.raises(ConflictError):
        purchasing.record_supplier_payment(pconn, "FILM-CO", "INV-1", amount_cents=1)


def test_invoice_due_before_issue_refused(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    with pytest.raises(ValidationError):
        invoice(
            pconn,
            number,
            [{"line_no": 1, "qty": 1, "unit_cents": 250}],
            issued="2026-12-28",
            due="2026-12-27",
        )
    same_day = invoice(
        pconn,
        number,
        [{"line_no": 1, "qty": 1, "unit_cents": 250}],
        issued="2026-12-28",
        due="2026-12-28",
    )
    assert same_day["due_at"] == "2026-12-28"


def test_void_is_idempotent_and_releases_match(pconn: sqlite3.Connection) -> None:
    number = approved(pconn)
    receive(pconn, number, (1, 100, 0))
    invoice(pconn, number, [{"line_no": 1, "qty": 100, "unit_cents": 250}])
    assert match_line(pconn, number)["status"] == "matched"
    purchasing.void_supplier_invoice(pconn, "FILM-CO", "INV-1", reason="wrong PO")
    again = purchasing.void_supplier_invoice(pconn, "FILM-CO", "INV-1")
    assert again["status"] == "void"
    assert match_line(pconn, number)["status"] == "awaiting_invoice"
    # The supplier's number stays taken even after voiding.
    with pytest.raises(ConflictError):
        invoice(pconn, number, [{"line_no": 1, "qty": 1, "unit_cents": 250}])


def test_same_invoice_number_other_supplier_is_fine(pconn: sqlite3.Connection) -> None:
    film = approved(pconn)
    glove = approved(
        pconn, [{"item_code": "GLOVES", "qty": 10, "unit_cents": 100}], supplier="GLOVE-CO"
    )
    invoice(pconn, film, [{"line_no": 1, "qty": 1, "unit_cents": 250}], ref="INV-88")
    other = invoice(
        pconn,
        glove,
        [{"line_no": 1, "qty": 1, "unit_cents": 100}],
        ref="INV-88",
        supplier="GLOVE-CO",
    )
    assert other["supplier_code"] == "GLOVE-CO"


# -- seeded invariant ---------------------------------------------------


def test_seeded_receipts_and_invoices_reconcile(pconn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    lines = [
        {
            "item_code": f"ITEM-{index}",
            "qty": rng.randint(10, 60),
            "unit_cents": rng.randint(50, 900),
        }
        for index in range(5)
    ]
    number = approved(pconn, lines)
    received = [0] * 5
    rejected = [0] * 5
    for _ in range(12):
        index = rng.randrange(5)
        got, bad = rng.randint(0, 20), rng.randint(0, 3)
        if got + bad == 0:
            continue
        order = purchasing.get_purchase_order(pconn, number)
        if order["status"] == "received":
            break
        receive(pconn, number, (index + 1, got, bad))
        received[index] += got
        rejected[index] += bad
    invoiced = [0] * 5
    invoiced_cents = [0] * 5
    for index in range(5):
        qty = rng.randint(0, received[index] + 5)
        if qty == 0:
            continue
        unit = int(lines[index]["unit_cents"]) + rng.choice([-5, 0, 0, 7])
        invoice(
            pconn,
            number,
            [{"line_no": index + 1, "qty": qty, "unit_cents": unit}],
            ref=f"INV-S{index}",
        )
        invoiced[index] += qty
        invoiced_cents[index] += qty * unit
    order = purchasing.get_purchase_order(pconn, number)
    for index, line in enumerate(order["lines"]):
        assert line["qty_received"] == received[index]
        assert line["qty_rejected"] == rejected[index]
        assert line["qty_outstanding"] == max(0, int(lines[index]["qty"]) - received[index])
        assert line["qty_over"] == max(0, received[index] - int(lines[index]["qty"]))
    match = purchasing.three_way_match(pconn, purchase_order_number=number)
    for index, row in enumerate(match["lines"]):
        assert row["qty_invoiced"] == invoiced[index]
        assert row["invoiced_cents"] == invoiced_cents[index]
        expected_variance = invoiced_cents[index] - invoiced[index] * int(
            lines[index]["unit_cents"]
        )
        assert row["price_variance_cents"] == expected_variance
    assert match["invoiced_cents"] == sum(invoiced_cents)
    assert match["received_cents"] == sum(
        received[i] * int(lines[i]["unit_cents"]) for i in range(5)
    )
