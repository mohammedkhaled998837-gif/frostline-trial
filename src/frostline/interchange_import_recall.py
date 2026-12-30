"""Recall handlers for snapshot import (format version 6).

Recalls are keyed by number, affected lots by recall plus lot,
exposures by recall plus customer, order reference, and lot, and
recoveries are an append-only ledger keyed operationally by
exposure, kind, quantity, reference, reason, recorder, and time.
A closed or cancelled recall is terminal: an identical re-import
converges, any rewrite is refused, and new or changed children
cannot be added under a pre-existing finished recall (restoring
finished history into a fresh database still works, because the
recall arrives in the same document).

Validation mirrors the recall service: scope ranges are ordered,
affected lots belong to the recalled product, containment stamps
agree, and exposure counters never account for more than shipped.
After each section lands the whole recall is checked -- a contained
or closed recall has no pending or blocked lots, a closed recall
has no outstanding units, and a cancelled recall contained and
recovered nothing. The recovery ledger lives in
``interchange_import_recall_recovery``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import ValidationError
from frostline.interchange_import_common import (
    _check_stamps,
    _existing_row,
    _field_upsert,
    _guard_numbered_parent,
    _int,
    _lookup,
    _opt_date,
    _opt_timestamp,
    _parent_row,
    _required_timestamp,
    _resolve_lot,
    _terminal_stamped_upsert,
    _text,
)
from frostline.inventory_common import LOT_STATUSES
from frostline.recall import RECALL_SEVERITIES, RECALL_STATUSES, TERMINAL_STATUSES
from frostline.validation import (
    optional_text,
    require_choice,
    require_code,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer

_CONTAINMENT = ("pending", "quarantined", "already_quarantined", "blocked")


def _recall_row(imp: _Importer, number: str) -> Any:
    return _parent_row(imp.conn, "recalls", "number", number, "recall")


def _guard_recall_child(
    imp: _Importer,
    recall: Any,
    *,
    existing_row: Any,
    fields: tuple[str, ...],
    values: tuple[Any, ...],
) -> None:
    """Refuse new or changed children under a finished recall."""
    _guard_numbered_parent(
        imp, "recalls", "recall", recall, TERMINAL_STATUSES, existing_row, fields, values
    )


def _check_recall_whole(imp: _Importer, number: str) -> None:
    """Whole-recall invariants, judged once a section has landed."""
    recall = _existing_row(imp.conn, "recalls", "number", number)
    if recall is None:
        return
    status = str(recall["status"])
    lots = imp.conn.execute(
        "SELECT containment FROM recall_lots WHERE recall_id = ?",
        (int(recall["id"]),),
    ).fetchall()
    containments = [str(lot["containment"]) for lot in lots]
    outstanding = _lookup(
        imp.conn,
        "SELECT COALESCE(SUM(shipped_units - returned_units "
        "- destroyed_units - written_off_units), 0) "
        "FROM recall_exposures WHERE recall_id = ?",
        (int(recall["id"]),),
    )
    recoveries = _lookup(
        imp.conn,
        "SELECT COUNT(*) FROM recall_recoveries WHERE recall_id = ?",
        (int(recall["id"]),),
    )
    problem = ""
    if status in ("contained", "closed") and any(
        containment in ("pending", "blocked") for containment in containments
    ):
        problem = "it still has pending or blocked lots"
    elif status == "closed" and outstanding:
        problem = f"it still has {outstanding} shipped units unaccounted for"
    elif status == "cancelled" and "quarantined" in containments:
        problem = "it already quarantined lots"
    elif status == "cancelled" and recoveries:
        problem = "it already has recorded recoveries"
    if problem:
        imp.errors.append(
            {
                "entity": "recalls",
                "key": number,
                "error": f"recall {number} is {status} but {problem}",
            }
        )


def import_recalls(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "product_id",
        "status",
        "severity",
        "reason",
        "scope_lot_codes",
        "scope_expiry_from",
        "scope_expiry_to",
        "scope_received_from",
        "scope_received_to",
        "write_off_reason",
        "note",
        "opened_at",
        "contained_at",
        "closed_at",
        "cancelled_at",
    )

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "number"), field="recall number")
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        sku = require_code(_text(row, "sku"), field="sku")
        product_id = imp._product_id(customer_code, sku)
        status = require_choice(
            _text(row, "status", default="open"), RECALL_STATUSES, field="status"
        )
        stamps = {
            "contained_at": _opt_timestamp(row, "contained_at"),
            "closed_at": _opt_timestamp(row, "closed_at"),
            "cancelled_at": _opt_timestamp(row, "cancelled_at"),
        }
        _check_stamps(
            f"recall {number}",
            status,
            stamps,
            {
                "contained_at": ("contained", "closed"),
                "closed_at": ("closed",),
                "cancelled_at": ("cancelled",),
            },
        )
        scope_codes = sorted(
            {
                require_code(code, field="scope lot code")
                for code in _text(row, "scope_lot_codes").split(",")
                if code.strip()
            }
        )
        scope_dates = {
            field: _opt_date(row, field)
            for field in (
                "scope_expiry_from",
                "scope_expiry_to",
                "scope_received_from",
                "scope_received_to",
            )
        }
        for label in ("expiry", "received"):
            start = scope_dates[f"scope_{label}_from"]
            end = scope_dates[f"scope_{label}_to"]
            if start and end and start > end:
                raise ValidationError(
                    f"recall {number} {label} scope starts {start} after it ends {end}"
                )
        values = (
            product_id,
            status,
            require_choice(
                _text(row, "severity", default="high"), RECALL_SEVERITIES, field="severity"
            ),
            require_text(_text(row, "reason"), field="reason"),
            ",".join(scope_codes),
            scope_dates["scope_expiry_from"],
            scope_dates["scope_expiry_to"],
            scope_dates["scope_received_from"],
            scope_dates["scope_received_to"],
            optional_text(_text(row, "write_off_reason"), field="write-off reason"),
            optional_text(_text(row, "note"), field="note"),
            _required_timestamp(row, "opened_at"),
            stamps["contained_at"],
            stamps["closed_at"],
            stamps["cancelled_at"],
        )
        existing_row = _existing_row(imp.conn, "recalls", "number", number)
        _terminal_stamped_upsert(
            imp,
            "recalls",
            number,
            existing_row,
            row=row,
            table="recalls",
            fields=fields,
            values=values,
            insert_prefix=("number",),
            prefix_values=(number,),
            label=f"recall {number}",
            terminal_statuses=TERMINAL_STATUSES,
        )

    imp._each("recalls", rows, handle)


def import_recall_lots(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "lot_code",
        "lot_status_at_open",
        "on_hand_units_at_open",
        "shipped_units_at_open",
        "containment",
        "containment_note",
        "contained_at",
    )
    touched: set[str] = set()

    def handle(row: dict[str, Any]) -> None:
        number = require_code(_text(row, "recall_number"), field="recall_number")
        recall = _recall_row(imp, number)
        touched.add(number)
        lot_code = require_code(_text(row, "lot_code"), field="lot_code")
        lot_id = _resolve_lot(
            imp.conn,
            require_code(_text(row, "customer_code"), field="customer_code"),
            require_code(_text(row, "sku"), field="sku"),
            lot_code,
        )
        lot = _parent_row(imp.conn, "lots", "id", lot_id, "lot")
        if int(lot["product_id"]) != int(recall["product_id"]):
            raise ValidationError(
                f"recall {number} lot {lot_code} is not a lot of the recalled product"
            )
        containment = require_choice(
            _text(row, "containment", default="pending"),
            _CONTAINMENT,
            field="containment",
        )
        contained_at = _opt_timestamp(row, "contained_at")
        _check_stamps(
            f"recall {number} lot {lot_code}",
            containment,
            {"contained_at": contained_at},
            {"contained_at": ("quarantined", "already_quarantined", "blocked")},
        )
        values = (
            lot_code,
            require_choice(
                _text(row, "lot_status_at_open"), LOT_STATUSES, field="lot status at open"
            ),
            require_non_negative_int(
                _int(row, "on_hand_units_at_open"), field="on-hand units at open"
            ),
            require_non_negative_int(
                _int(row, "shipped_units_at_open"), field="shipped units at open"
            ),
            containment,
            optional_text(_text(row, "containment_note"), field="containment note"),
            contained_at,
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM recall_lots WHERE recall_id = ? AND lot_id = ?",
            (int(recall["id"]), lot_id),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_recall_child(imp, recall, existing_row=existing_row, fields=fields, values=values)
        _field_upsert(
            imp,
            "recall_lots",
            f"{number}/{lot_code}",
            existing,
            table="recall_lots",
            fields=fields,
            values=values,
            insert_prefix=("recall_id", "lot_id"),
            insert_values=(int(recall["id"]), lot_id, *values),
        )

    imp._each("recall_lots", rows, handle)
    for number in sorted(touched):
        _check_recall_whole(imp, number)


def _exposure_key(imp: _Importer, row: dict[str, Any]) -> tuple[Any, int, int, str]:
    """Recall row, customer id, lot id, and order reference for a row."""
    number = require_code(_text(row, "recall_number"), field="recall_number")
    recall = _recall_row(imp, number)
    customer_code = require_code(_text(row, "customer_code"), field="customer_code")
    customer = _parent_row(imp.conn, "customers", "code", customer_code, "customer")
    lot_id = _resolve_lot(
        imp.conn,
        require_code(_text(row, "lot_customer_code"), field="lot_customer_code"),
        require_code(_text(row, "lot_sku"), field="lot_sku"),
        require_code(_text(row, "lot_code"), field="lot_code"),
    )
    lot = _parent_row(imp.conn, "lots", "id", lot_id, "lot")
    if int(lot["product_id"]) != int(recall["product_id"]):
        raise ValidationError(f"recall {number} exposure lot is not a lot of the recalled product")
    reference = require_code(_text(row, "order_reference"), field="order_reference")
    return recall, int(customer["id"]), lot_id, reference


def import_recall_exposures(imp: _Importer, rows: list[Any]) -> None:
    fields = (
        "shipped_units",
        "returned_units",
        "destroyed_units",
        "written_off_units",
        "notified_at",
        "note",
    )
    touched: set[str] = set()

    def handle(row: dict[str, Any]) -> None:
        recall, customer_id, lot_id, reference = _exposure_key(imp, row)
        number = str(recall["number"])
        touched.add(number)
        shipped = require_positive_int(_int(row, "shipped_units"), field="shipped units")
        counters = tuple(
            require_non_negative_int(_int(row, field), field=field)
            for field in ("returned_units", "destroyed_units", "written_off_units")
        )
        if sum(counters) > shipped:
            raise ValidationError(
                f"recall {number} exposure {reference} accounts for "
                f"{sum(counters)} of {shipped} shipped units"
            )
        values = (
            shipped,
            *counters,
            _opt_timestamp(row, "notified_at"),
            optional_text(_text(row, "note"), field="note"),
        )
        existing_row = imp.conn.execute(
            "SELECT * FROM recall_exposures WHERE recall_id = ? "
            "AND customer_id = ? AND order_reference = ? AND lot_id = ?",
            (int(recall["id"]), customer_id, reference, lot_id),
        ).fetchone()
        existing = int(existing_row["id"]) if existing_row is not None else None
        _guard_recall_child(imp, recall, existing_row=existing_row, fields=fields, values=values)
        _field_upsert(
            imp,
            "recall_exposures",
            f"{number}/{reference}",
            existing,
            table="recall_exposures",
            fields=fields,
            values=values,
            insert_prefix=("recall_id", "customer_id", "order_reference", "lot_id"),
            insert_values=(
                int(recall["id"]),
                customer_id,
                reference,
                lot_id,
                *values,
            ),
        )

    imp._each("recall_exposures", rows, handle)
    for number in sorted(touched):
        _check_recall_whole(imp, number)


# Shared with the recovery-ledger handler.
recall_row = _recall_row
exposure_key = _exposure_key
check_recall_whole = _check_recall_whole
guard_recall_child = _guard_recall_child
