"""Cleaning and presentation for location quarantine holds.

The canonical shapes of one hold row -- zone kinds, field
order, and the cleaners every door judges wording and the
review date through -- live here so the service and the snapshot
importer spell the same judgements once. Stored rows are judged
fail-closed before they are shown: canonical location code, zone
kind, reason, note, review date, actors, and stamps, with the
release stamps agreeing with the last update.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.holds_common import (
    choice_cleaner,
    clean_review_by,
    hold_fields,
    id_cleaner,
    incoherent_factory,
    note_cleaner,
    present_checked,
    reason_cleaner,
)
from frostline.validation import require_code

ZONE_KINDS: tuple[str, ...] = ("quality", "pest", "temperature", "damage", "other")
FIELDS = hold_fields("location_code", "zone_kind", "reason", "note", "review_by")

_clean_reason = reason_cleaner("quarantine reason")
_clean_note = note_cleaner("quarantine note")
_clean_review_by = clean_review_by
_clean_id = id_cleaner("quarantine hold")
_incoherent = incoherent_factory("location quarantine hold")
_clean_kind = choice_cleaner(ZONE_KINDS, "quarantine zone kind")


def _present(row: sqlite3.Row) -> dict[str, Any]:
    """One stored hold, judged fail-closed before it is shown."""
    return present_checked(
        row,
        fields=FIELDS,
        incoherent=_incoherent,
        build_checks=lambda row: (
            ("location_code", require_code(row["location_code"], field="location code")),
            ("zone_kind", _clean_kind(row["zone_kind"])),
            ("reason", _clean_reason(row["reason"])),
            ("note", _clean_note(row["note"])),
            ("review_by", _clean_review_by(row["review_by"] or None)),
            ("release_note", _clean_note(row["release_note"], field="release note")),
        ),
    )
