"""Return-line handler for snapshot import (format version 4).

Lines are keyed by RMA plus product. A closed or cancelled RMA is
terminal: an identical re-import converges, any rewrite is refused,
and new or changed lines cannot be added under a pre-existing
terminal RMA (restoring finished history into a fresh database still
works, because the RMA arrives in the same document). Line counters
mirror the schema CHECKs, so an imported line can never disposition
more units than it received. Re-exported from
``interchange_import_returns`` so handler discovery is unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _lookup,
    _opt_date,
    _optional_code,
    _text,
)
from frostline.returns import TERMINAL_STATUSES
from frostline.validation import (
    optional_text,
    require_code,
    require_non_negative_int,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _lot_id(imp: _Importer, product_id: int, lot_code: str, number: str) -> int | None:
    if not lot_code:
        return None
    found = _lookup(
        imp.conn,
        "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?",
        (product_id, lot_code),
    )
    if found is None:
        raise NotFoundError("lot", f"{number}/{lot_code}")
    return found


def import_return_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "expected_qty",
        "received_qty",
        "restocked_qty",
        "quarantined_qty",
        "disposed_qty",
        "unit_value_cents",
        "lot_id",
        "restock_lot_id",
        "location_id",
        "expiry_date",
        "disposition_note",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "return_number"), field="return_number")
        rma = imp.conn.execute(
            "SELECT * FROM return_authorizations WHERE number = ?", (number,)
        ).fetchone()
        if rma is None:
            raise NotFoundError("return authorization", number)
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        product_id = imp._product_id(customer_code, sku)
        if int(rma["customer_id"]) != _lookup(
            imp.conn, "SELECT id FROM customers WHERE code = ?", (customer_code,)
        ):
            raise ValidationError(
                f"return {number} belongs to another customer, not {customer_code}"
            )
        expected = require_positive_int(_int(row, "expected_qty"), field="expected_qty")
        received = require_non_negative_int(_int(row, "received_qty"), field="received_qty")
        restocked = require_non_negative_int(_int(row, "restocked_qty"), field="restocked_qty")
        quarantined = require_non_negative_int(
            _int(row, "quarantined_qty"), field="quarantined_qty"
        )
        disposed = require_non_negative_int(_int(row, "disposed_qty"), field="disposed_qty")
        if received > expected:
            raise ValidationError(
                f"return {number} line {sku}: received {received} exceeds expected {expected}"
            )
        if restocked + quarantined + disposed > received:
            raise ValidationError(
                f"return {number} line {sku}: dispositioned "
                f"{restocked + quarantined + disposed} exceeds received {received}"
            )
        lot_code = _optional_code(row, "lot_code")
        restock_lot_code = _optional_code(row, "restock_lot_code")
        location_code = _optional_code(row, "location_code")
        location_id = (
            _lookup(imp.conn, "SELECT id FROM locations WHERE code = ?", (location_code,))
            if location_code
            else None
        )
        if location_code and location_id is None:
            raise NotFoundError("location", location_code)
        values = (
            expected,
            received,
            restocked,
            quarantined,
            disposed,
            require_non_negative_int(_int(row, "unit_value_cents"), field="unit_value_cents"),
            _lot_id(imp, product_id, lot_code, number),
            _lot_id(imp, product_id, restock_lot_code, number),
            location_id,
            _opt_date(row, "expiry_date"),
            optional_text(_text(row, "disposition_note"), field="disposition_note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM return_lines WHERE return_id = ? AND product_id = ?",
            (int(rma["id"]), product_id),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        terminal = str(rma["status"]) in TERMINAL_STATUSES and not imp.was_created(
            "return_authorizations", number
        )
        if existing is None and terminal:
            raise StateError(f"return {number} is {rma['status']}; lines cannot be added to it")

        def before_update() -> None:
            if terminal and values != tuple(existing_row[field] for field in fields):
                raise StateError(
                    f"return {number} is {rma['status']}; its lines cannot be rewritten"
                )

        imp.upsert(
            "return_lines",
            f"{number}/{customer_code}/{sku}",
            existing,
            insert_sql=(
                "INSERT INTO return_lines (return_id, product_id, "
                "expected_qty, received_qty, restocked_qty, "
                "quarantined_qty, disposed_qty, unit_value_cents, lot_id, "
                "restock_lot_id, location_id, expiry_date, "
                "disposition_note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            insert_params=(int(rma["id"]), product_id, *values),
            update_sql=(
                "UPDATE return_lines SET expected_qty = ?, received_qty = ?, "
                "restocked_qty = ?, quarantined_qty = ?, disposed_qty = ?, "
                "unit_value_cents = ?, lot_id = ?, restock_lot_id = ?, "
                "location_id = ?, expiry_date = ?, disposition_note = ? "
                "WHERE id = ?"
            ),
            update_params=(*values, existing),
            before_update=before_update,
        )

    imp._each("return_lines", rows, handle)
