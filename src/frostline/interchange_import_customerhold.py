"""Customer hold handlers for snapshot import (version 38).

A hold is named by its customer code and the moment it was
placed: releasing frees the customer, so a later hold for the
same customer is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case customer code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release
stamps that agree with the status and with the last update
-- so a restored hold fences (or does not fence) its customer
exactly as the source one did. A released hold is terminal:
an identical re-import converges, but import never rewrites
or resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming
active hold must not leave the customer with two active
holds, the rule the service applies at placing. When the
customer register is present the customer must be real (a
closed customer still restores its history); without the
register the code alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.customerhold import STATUSES
from frostline.customerhold_register import _CLEANERS, FIELDS
from frostline.interchange_import_common import _require_register_customer
from frostline.interchange_import_holds import _category_severity_hold_importer

import_customer_holds = _category_severity_hold_importer(
    table="customer_holds",
    key_field="customer_code",
    code_label="customer code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="customer hold",
    status_field="customer hold status",
    entity="customer",
    hold_name="hold",
    restore="holds",
    require_register=_require_register_customer,
    cleaners=_CLEANERS,
)
