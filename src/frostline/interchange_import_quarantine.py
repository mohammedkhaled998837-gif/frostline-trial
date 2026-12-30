"""Location quarantine hold handlers for snapshot import (version 33).

A hold is named by its location code and the moment it was
placed: releasing frees the location, so a later hold for the
same location is separate history a restore must keep. Row
shapes are judged canonical, exactly as the service stores
them -- an upper-case location code, a known zone kind,
spacing-collapsed reason and notes free of hostile or lookalike
text, a canonical review date, and release stamps that agree
with the status and with the last update -- so a restored hold
fences (or does not fence) its location exactly as the source
one did. A released hold is terminal: an identical re-import
converges, but import never rewrites or resurrects one, while
an active hold the source has since released is released here
under ``update``. An incoming active hold must not leave the
location with two active holds, the rule the service applies
at placing. When the location register is present the location
must be real (a decommissioned location still restores its
history); without the register the code alone is recorded, as
at placing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from frostline.holds_common import STATUSES
from frostline.interchange_import_common import (
    _canonical,
    _require_register_location,
    _text,
)
from frostline.interchange_import_holds import _finish_hold_row, _import_holds
from frostline.quarantine_common import (
    FIELDS,
    _clean_kind,
    _clean_note,
    _clean_reason,
    _clean_review_by,
)
from frostline.validation import require_code

if TYPE_CHECKING:
    from frostline.interchange_import import _Importer


def _hold_row(row: dict[str, Any]) -> tuple[Any, ...]:
    location = _canonical(
        row, "location_code", require_code(_text(row, "location_code"), field="location code")
    )
    kind = _canonical(row, "zone_kind", _clean_kind(_text(row, "zone_kind")))
    reason = _canonical(row, "reason", _clean_reason(_text(row, "reason")))
    note = _canonical(row, "note", _clean_note(_text(row, "note")))
    review_by = _canonical(row, "review_by", _clean_review_by(_text(row, "review_by")))
    return _finish_hold_row(
        row,
        (location, kind, reason, note, review_by),
        noun="location quarantine hold",
        statuses=STATUSES,
        status_field="quarantine hold status",
        clean_note=_clean_note,
    )


def import_location_quarantine_holds(imp: _Importer, rows: list[Any]) -> None:
    _import_holds(
        imp,
        rows,
        table="location_quarantine_holds",
        key_field="location_code",
        fields=FIELDS,
        noun="location quarantine hold",
        entity="location",
        hold_name="quarantine hold",
        restore="quarantine holds",
        require_register=_require_register_location,
        hold_row=_hold_row,
    )
