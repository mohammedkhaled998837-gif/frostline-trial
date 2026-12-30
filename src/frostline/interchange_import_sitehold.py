"""Site hold handlers for snapshot import (version 44).

A hold is named by its site code and the moment it was
placed: releasing frees the site, so a later hold for the
same site is separate history a restore must keep. Row shapes
are judged canonical, exactly as the service stores them --
an upper-case site code, a known category and severity,
spacing-collapsed reason and notes free of hostile or
lookalike text, a canonical review date, and release stamps
that agree with the status and with the last update -- so a
restored hold fences (or does not fence) its site exactly as
the source one did. A released hold is terminal: an identical
re-import converges, but import never rewrites or resurrects
one, while an active hold the source has since released is
released here under ``update``. An incoming active hold must
not leave the site with two active holds, the rule the
service applies at placing. When the site register is
present the site must be real (a closed site still restores
its history, so the fence is not lost with the register);
without the register the code alone is recorded, as at
placing.
"""

from __future__ import annotations

from frostline.interchange_import_common import _require_register_site
from frostline.interchange_import_holds import _category_severity_hold_importer
from frostline.sitehold import _CLEANERS, FIELDS, STATUSES

import_site_holds = _category_severity_hold_importer(
    table="site_holds",
    key_field="site_code",
    code_label="site code",
    fields=FIELDS,
    statuses=STATUSES,
    noun="site hold",
    status_field="site hold status",
    entity="site",
    hold_name="operations hold",
    restore="holds",
    require_register=_require_register_site,
    cleaners=_CLEANERS,
)
