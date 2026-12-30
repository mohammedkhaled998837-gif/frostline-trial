"""Cleaning and presentation for supplier quality holds.

The canonical shapes of one hold row -- categories, field
order, and the cleaners every door judges wording and the
review date through -- live here so the service
and the snapshot importer spell the same judgements once. Stored
rows are judged fail-closed before they are shown: canonical
supplier code, category, severity, reason, note, review date,
actors, and stamps, with the release stamps agreeing with the
last update.
"""

from __future__ import annotations

from frostline.holds_common import hold_cleaners, hold_fields

CATEGORIES: tuple[str, ...] = (
    "quality",
    "contamination",
    "temperature",
    "documentation",
    "audit",
    "other",
)
FIELDS = hold_fields("supplier_code", "category", "severity", "reason", "note", "review_by")

_CLEANERS = hold_cleaners(
    label="supplier hold",
    incoherent_label="supplier quality hold",
    categories=CATEGORIES,
    code_field="supplier_code",
    code_label="supplier code",
    fields=FIELDS,
)
