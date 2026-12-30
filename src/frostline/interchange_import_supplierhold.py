"""Supplier quality hold handlers for snapshot import (version 34).

A hold is named by its supplier code and the moment it was
placed: releasing frees the supplier, so a later hold for the
same supplier is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case supplier code, a known category and
severity, spacing-collapsed reason and notes free of hostile
or lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its supplier exactly
as the source one did. A released hold is terminal: an
identical re-import converges, but import never rewrites or
resurrects one, while an active hold the source has since
released is released here under ``update``. An incoming active
hold must not leave the supplier with two active holds, the
rule the service applies at placing. When the supplier
register is present the supplier must be real (a closed
supplier still restores its history); without the register
the code alone is recorded, as at placing.
"""

from __future__ import annotations

from frostline.holds_common import STATUSES
from frostline.interchange_import_common import _require_register_supplier
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.supplierhold_common import _CLEANERS, FIELDS

import_supplier_quality_holds = _category_severity_hold_importer(
    table="supplier_quality_holds",
    key_field="supplier_code",
    code_label="supplier code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="supplier quality hold",
    status_field="supplier hold status",
    entity="supplier",
    hold_name="quality hold",
    restore="quality holds",
    require_register=_require_register_supplier,
    cleaners=_CLEANERS,
)
