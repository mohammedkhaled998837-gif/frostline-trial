"""Customer service level handler for snapshot import (version 3).

Service levels are keyed by customer code, one row per customer.
Targets are exact integers (lead hours, OTIF basis points, excursion
tolerance minutes) validated against the same ranges the SLA service
enforces. There are no default targets: a row creating a new service
level must state all three, or it is a row error, mirroring the first
``sla.set_service_level``; a row updating a stored level may omit a
target and keeps the stored value. A closed customer cannot gain a
service level this import did not itself create; an identical
re-import of a level the customer already carries still converges,
and restoring into a fresh database works because the customer
arrives in the same document.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.errors import NotFoundError, ValidationError
from frostline.interchange_import_common import (
    _existing_id,
    _guard_closed_customer,
    _opt_date,
    _opt_int,
    _stamped_upsert,
    _text,
)
from frostline.sla import MAX_LEAD_HOURS, MAX_TOLERANCE_MINUTES
from frostline.validation import optional_text, require_code, require_int_range

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def import_customer_service_levels(imp: _Importer, rows: list[Any]) -> None:
    def handle(row: dict[str, Any]) -> None:
        customer_code = require_code(_text(row, "customer_code"), field="customer_code")
        customer = imp.conn.execute(
            "SELECT * FROM customers WHERE code = ?", (customer_code,)
        ).fetchone()
        if customer is None:
            raise NotFoundError("customer", customer_code)
        customer_id = int(customer["id"])
        existing_row = imp.conn.execute(
            "SELECT * FROM customer_service_levels WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        existing = _existing_id(existing_row)

        def target(field: str, *, minimum: int, maximum: int) -> int:
            stated = _opt_int(row, field)
            if stated is None:
                if existing_row is None:
                    raise ValidationError(
                        f"{field} is required for a new service level for "
                        f"{customer_code}; there is no default target"
                    )
                stated = int(existing_row[field])
            return require_int_range(stated, field=field, minimum=minimum, maximum=maximum)

        values = (
            target("dispatch_lead_hours", minimum=1, maximum=MAX_LEAD_HOURS),
            target("otif_target_bp", minimum=0, maximum=10000),
            target(
                "excursion_tolerance_minutes",
                minimum=0,
                maximum=MAX_TOLERANCE_MINUTES,
            ),
            _opt_date(row, "effective_from"),
            optional_text(_text(row, "note"), field="note"),
        )
        fields = (
            "dispatch_lead_hours",
            "otif_target_bp",
            "excursion_tolerance_minutes",
            "effective_from",
            "note",
        )
        _guard_closed_customer(
            imp,
            customer=customer,
            customer_code=customer_code,
            existing_row=existing_row,
            fields=fields,
            values=values,
            message=(
                f"customer {customer_code} is closed; service levels "
                "cannot be set for a closed customer"
            ),
        )
        _stamped_upsert(
            imp,
            "customer_service_levels",
            customer_code,
            existing,
            row=row,
            table="customer_service_levels",
            fields=fields,
            values=values,
            insert_prefix=("customer_id",),
            prefix_values=(customer_id,),
        )

    imp._each("customer_service_levels", rows, handle)
