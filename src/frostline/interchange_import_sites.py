"""Inter-site transfer handlers for snapshot import.

Transfers carry their lifecycle state with them: a dispatched
transfer's units are already absent from stock (the dispatch
movement removed them), so importing the record restores the
in-transit accounting without touching the ledger. Received and
cancelled transfers are terminal — an identical re-import
converges, a different one is refused — and new lines cannot be
added to a finished transfer that this import did not itself
create.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import StateError, ValidationError
from frostline.interchange_import_common import (
    _int,
    _opt_timestamp,
    _resolve,
    _terminal_field_upsert,
    _text,
)
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_site_transfers(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "from_site_id",
        "to_site_id",
        "status",
        "carrier",
        "note",
        "dispatched_at",
        "closed_at",
    )

    def handle(row: dict[str, Any]) -> None:
        reference = require_code(_text(row, "reference"), field="reference")
        from_code = require_code(_text(row, "from_site_code"), field="from_site_code")
        to_code = require_code(_text(row, "to_site_code"), field="to_site_code")
        if from_code == to_code:
            raise ValidationError(f"transfer {reference}: from and to sites must differ")
        from_site_id = _resolve(
            imp.conn, "SELECT id FROM sites WHERE code = ?", (from_code,), "site", from_code
        )
        to_site_id = _resolve(
            imp.conn, "SELECT id FROM sites WHERE code = ?", (to_code,), "site", to_code
        )
        values = (
            from_site_id,
            to_site_id,
            require_choice(
                _text(row, "status", default="draft"),
                ("draft", "dispatched", "partially_received", "received", "cancelled"),
                field="status",
            ),
            optional_text(_text(row, "carrier"), field="carrier"),
            optional_text(_text(row, "note"), field="note"),
            _opt_timestamp(row, "dispatched_at"),
            _opt_timestamp(row, "closed_at"),
        )
        if values[2] in ("dispatched", "partially_received", "received") and not values[5]:
            raise ValidationError(f"transfer {reference} is {values[2]} but has no dispatched_at")
        existing_row = imp.conn.execute(
            "SELECT * FROM site_transfers WHERE reference = ?", (reference,)
        ).fetchone()
        _terminal_field_upsert(
            imp,
            "site_transfers",
            reference,
            existing_row,
            fields,
            values,
            row,
            label=f"transfer {reference}",
            terminal_statuses=("received", "cancelled"),
            key_field="reference",
            insert_split=5,
        )

    imp._each("site_transfers", rows, handle)


def _location_site_id(imp: _Importer, location_id: int) -> int | None:
    row = imp.conn.execute(
        "SELECT ch.site_id AS site_id FROM locations l "
        "JOIN chambers ch ON ch.id = l.chamber_id WHERE l.id = ?",
        (location_id,),
    ).fetchone()
    if row is None or row["site_id"] is None:
        return None
    return int(row["site_id"])


def import_site_transfer_lines(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "qty_planned",
        "qty_dispatched",
        "qty_received",
        "qty_damaged",
        "qty_short",
    )

    def handle(row: dict[str, Any]) -> None:
        reference = require_code(_text(row, "transfer_reference"), field="transfer_reference")
        transfer = imp.conn.execute(
            "SELECT * FROM site_transfers WHERE reference = ?", (reference,)
        ).fetchone()
        if transfer is None:
            raise StateError(f"transfer {reference} does not exist")
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        lot_code = require_code(_text(row, "lot_code"), field="lot_code")
        product_id = imp._product_id(customer_code, sku)
        lot_id = _resolve(
            imp.conn,
            "SELECT id FROM lots WHERE product_id = ? AND lot_code = ?",
            (product_id, lot_code),
            "lot",
            f"{customer_code}/{sku}/{lot_code}",
        )
        from_code = require_code(_text(row, "from_location_code"), field="from_location_code")
        to_code = require_code(_text(row, "to_location_code"), field="to_location_code")
        from_location_id = _resolve(
            imp.conn,
            "SELECT id FROM locations WHERE code = ?",
            (from_code,),
            "location",
            from_code,
        )
        to_location_id = _resolve(
            imp.conn,
            "SELECT id FROM locations WHERE code = ?",
            (to_code,),
            "location",
            to_code,
        )
        # A line whose locations sit at other sites than the
        # transfer names is not the transfer it claims to belong to.
        for location_id, location_code, site_id, side in (
            (from_location_id, from_code, int(transfer["from_site_id"]), "from"),
            (to_location_id, to_code, int(transfer["to_site_id"]), "to"),
        ):
            actual = _location_site_id(imp, location_id)
            if actual is not None and actual != site_id:
                raise StateError(
                    f"transfer {reference}: {side} location {location_code} "
                    "belongs to a different site"
                )
        values = (
            require_positive_int(_int(row, "qty_planned"), field="qty_planned"),
            require_non_negative_int(_int(row, "qty_dispatched"), field="qty_dispatched"),
            require_non_negative_int(_int(row, "qty_received"), field="qty_received"),
            require_non_negative_int(_int(row, "qty_damaged"), field="qty_damaged"),
            require_non_negative_int(_int(row, "qty_short"), field="qty_short"),
        )
        if values[1] > values[0]:
            raise ValidationError(
                f"transfer {reference} line {lot_code}: dispatched exceeds planned"
            )
        if values[2] + values[3] + values[4] > values[1]:
            raise ValidationError(
                f"transfer {reference} line {lot_code}: "
                "received, damaged, and short exceed dispatched"
            )
        existing_row = imp.conn.execute(
            "SELECT * FROM site_transfer_lines WHERE transfer_id = ? AND lot_id = ? "
            "AND from_location_id = ? AND to_location_id = ?",
            (int(transfer["id"]), lot_id, from_location_id, to_location_id),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        key = f"{reference}/{customer_code}/{sku}/{lot_code}/{from_code}->{to_code}"
        if (
            existing is None
            and str(transfer["status"]) in ("received", "cancelled")
            and not imp.was_created("site_transfers", reference)
        ):
            raise StateError(
                f"transfer {reference} is {transfer['status']}; "
                "snapshot import cannot add lines to it"
            )
        _terminal_field_upsert(
            imp,
            "site_transfer_lines",
            key,
            # Lines have no status of their own; the transfer's
            # terminal state pins them.
            _LineStatusRow(existing_row, str(transfer["status"]))
            if existing_row is not None
            else None,
            label=f"transfer {reference} line {lot_code}",
            terminal_statuses=("received", "cancelled"),
            table="site_transfer_lines",
            fields=fields,
            values=values,
            insert_prefix=("transfer_id", "lot_id", "from_location_id", "to_location_id"),
            insert_values=(
                int(transfer["id"]),
                lot_id,
                from_location_id,
                to_location_id,
                *values,
            ),
        )

    imp._each("site_transfer_lines", rows, handle)


class _LineStatusRow:
    """Existing line values plus its transfer's status, for the guard."""

    def __init__(self, row: Any, status: str) -> None:
        self._row = row
        self._status = status

    def __getitem__(self, field: str) -> Any:
        if field == "status":
            return self._status
        return self._row[field]
