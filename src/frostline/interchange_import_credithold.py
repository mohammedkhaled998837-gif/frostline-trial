"""Customer credit hold handlers for snapshot import (version 32).

A hold is named by its customer code and the moment it was
placed: releasing frees the customer, so a later hold for the
same customer is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case customer code, a spacing-collapsed reason
and notes free of hostile or lookalike text, an exact
non-negative exposure in cents, and release stamps that agree
with the status and with the last update -- so a restored hold
blocks (or does not block) credit exactly as the source one
did. A released hold is terminal: an identical re-import
converges, but import never rewrites or resurrects one, while
an active hold the source has since released is released here
under ``update``. An incoming active hold must not leave the
customer with two active holds, the rule the service applies
at placing. When the customer register is present the customer
must be real (a closed customer still restores its history);
without the register the code alone is recorded, as at
placing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.credithold_common import (
    FIELDS,
    _clean_exposure,
    _clean_note,
    _clean_reason,
)
from frostline.errors import ValidationError
from frostline.holds_common import STATUSES
from frostline.interchange_import_common import (
    _canonical,
    _int,
    _require_register_customer,
    _text,
)
from frostline.interchange_import_holds import _finish_hold_row, _import_holds
from frostline.validation import require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _hold_row(row: dict[str, Any]) -> tuple[Any, ...]:
    customer = _canonical(
        row, "customer_code", require_code(_text(row, "customer_code"), field="customer code")
    )
    reason = _canonical(row, "reason", _clean_reason(_text(row, "reason")))
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    if "exposure_cents" not in row:
        raise ValidationError("exposure_cents is required, got no exposure_cents")
    exposure = _clean_exposure(_int(row, "exposure_cents"))
    return _finish_hold_row(
        row,
        (customer, reason, note, exposure),
        noun="customer credit hold",
        statuses=STATUSES,
        status_field="credit hold status",
        clean_note=_clean_note,
    )


def import_customer_credit_holds(imp: _Importer, rows: list[Any]) -> None:
    _import_holds(
        imp,
        rows,
        table="customer_credit_holds",
        key_field="customer_code",
        fields=FIELDS,
        noun="customer credit hold",
        entity="customer",
        hold_name="credit hold",
        restore="credit holds",
        require_register=_require_register_customer,
        hold_row=_hold_row,
    )
