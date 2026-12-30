"""Cleaning and presentation for the customer credit-hold register.

The service in :mod:`frostline.credithold` owns the register's
behaviour; this module owns what a canonical hold looks like.
Every stored row is judged fail-closed before it is shown or
acted on: canonical customer code, reason, note, exposure,
actors, and stamps, with the release stamps agreeing with the
last update (releasing stamps both in one write, and a released
hold cannot change afterwards).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from frostline.holds_common import (
    hold_fields,
    id_cleaner,
    incoherent_factory,
    note_cleaner,
    present_checked,
    reason_cleaner,
)
from frostline.money import format_money
from frostline.validation import require_code, require_non_negative_int

FIELDS = hold_fields("customer_code", "reason", "note", "exposure_cents")

_clean_reason = reason_cleaner("credit hold reason")
_clean_note = note_cleaner("credit hold note")
_clean_id = id_cleaner("credit hold")
_incoherent = incoherent_factory("customer credit hold")


def _clean_exposure(value: int) -> int:
    return require_non_negative_int(value, field="exposure")


def _present(row: sqlite3.Row) -> dict[str, Any]:
    """One stored hold, judged fail-closed before it is shown."""
    shown = present_checked(
        row,
        fields=FIELDS,
        incoherent=_incoherent,
        build_checks=lambda row: (
            ("customer_code", require_code(row["customer_code"], field="customer code")),
            ("reason", _clean_reason(row["reason"])),
            ("note", _clean_note(row["note"])),
            ("exposure_cents", _clean_exposure(row["exposure_cents"])),
            ("release_note", _clean_note(row["release_note"], field="release note")),
        ),
    )
    shown["exposure"] = format_money(int(row["exposure_cents"]))
    return shown
