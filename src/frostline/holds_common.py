"""Shared shapes for the one-active-hold registers.

The hold registers are the same register wearing different
wording: one active hold per keyed code, a reason and an
optional note, release stamps that agree with the last update,
and stored rows judged fail-closed before they are shown. The
mechanics live here once; each domain module keeps its own field
list, vocabularies, and error wording by binding these factories
with its labels.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from frostline.blackout_common import _judge_release_stamps
from frostline.errors import DatabaseError, ValidationError
from frostline.validation import (
    clean_collapsed_text,
    optional_date,
    require_choice,
    require_code,
)

MAX_REASON = 200
MAX_NOTE = 200
MAX_ID = 2**63 - 1
STATUSES: tuple[str, ...] = ("active", "released")
SEVERITIES: tuple[str, ...] = ("minor", "major", "critical")
# Closing fields of every hold row, after its own measured fields:
# the status, the creation and update stamps, and the release.
STAMP_FIELDS: tuple[str, ...] = (
    "status",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
    "released_at",
    "released_by",
    "release_note",
)


def hold_fields(*head: str) -> tuple[str, ...]:
    """One hold register's field order: its own fields, then stamps."""
    return (*head, *STAMP_FIELDS)


def choice_cleaner(values: tuple[str, ...], field: str) -> Callable[[str], str]:
    """The vocabulary cleaner for one register, wording fixed once."""

    def clean(value: str) -> str:
        return require_choice(value, values, field=field)

    return clean


def reason_cleaner(field: str) -> Callable[[str], str]:
    """The reason cleaner for one register, wording fixed once."""

    def clean(value: str) -> str:
        return clean_collapsed_text(value, field=field, maximum=MAX_REASON, required=True)

    return clean


def note_cleaner(field: str) -> Callable[..., str]:
    """The note cleaner for one register; callers may reword it."""

    def clean(value: str | None, *, field: str = field) -> str:
        if value is None:
            return ""
        return clean_collapsed_text(value, field=field, maximum=MAX_NOTE, required=False)

    return clean


def clean_review_by(value: str | None) -> str:
    # optional_date strips and parses without judging the type, so
    # a blob or integer review date crashed raw; judge it here, the
    # way every other field's cleaner judges its input.
    if value is not None and not isinstance(value, str):
        raise ValidationError(f"review by must be a date like 2027-01-15, got {value!r}")
    return optional_date(value, field="review by")


def id_cleaner(label: str) -> Callable[[int], int]:
    """The hold-id cleaner for one register, wording fixed once."""

    def clean(hold_id: int) -> int:
        if type(hold_id) is not int or not 1 <= hold_id <= MAX_ID:
            raise ValidationError(f"{label} id must be a positive integer, got {hold_id!r}")
        return hold_id

    return clean


def incoherent_factory(label: str) -> Callable[[sqlite3.Row, str], DatabaseError]:
    """The incoherent-row error for one register, label fixed once."""

    def incoherent(row: sqlite3.Row, reason: str) -> DatabaseError:
        return DatabaseError(f"{label} row {row['id']} is incoherent: {reason}")

    return incoherent


def present_hold(
    row: sqlite3.Row,
    *,
    fields: tuple[str, ...],
    incoherent: Callable[[sqlite3.Row, str], DatabaseError],
    checks: Iterable[tuple[str, Any]],
) -> dict[str, Any]:
    """One stored hold, judged fail-closed before it is shown.

    ``checks`` pairs each domain field with its cleaned value; a
    stored value that is not already canonical is incoherent, as
    are a non-positive id, an unknown status, and release stamps
    that disagree with the last update.
    """
    try:
        if type(row["id"]) is not int or not 1 <= row["id"] <= MAX_ID:
            raise incoherent(row, "id is not a positive integer")
        if row["status"] not in STATUSES:
            raise incoherent(row, f"unknown status {row['status']!r}")
        for field, cleaned in checks:
            if cleaned != row[field]:
                raise incoherent(row, f"{field} is not canonical")
        _judge_release_stamps(row, incoherent)
    except (ValidationError, OverflowError) as exc:
        raise incoherent(row, str(exc)) from None
    return {"id": int(row["id"]), **{field: row[field] for field in fields}}


def present_checked(
    row: sqlite3.Row,
    *,
    fields: tuple[str, ...],
    incoherent: Callable[[sqlite3.Row, str], DatabaseError],
    build_checks: Callable[[sqlite3.Row], Iterable[tuple[str, Any]]],
) -> dict[str, Any]:
    """Present one hold, judging its stored fields fail-closed.

    The domain cleaners run while the checks tuple is built, so
    building it inside the conversion here keeps a blob, integer,
    or lookalike stored value incoherent instead of escaping as
    a caller-style validation error.
    """
    try:
        checks = build_checks(row)
    except (ValidationError, OverflowError) as exc:
        raise incoherent(row, str(exc)) from None
    return present_hold(row, fields=fields, incoherent=incoherent, checks=checks)


def hold_presenter(
    *,
    code_field: str,
    code_label: str,
    fields: tuple[str, ...],
    incoherent: Callable[[sqlite3.Row, str], DatabaseError],
    clean_category: Callable[[str], str],
    clean_severity: Callable[[str], str],
    clean_reason: Callable[[str], str],
    clean_note: Callable[..., str],
    clean_review_by: Callable[[str | None], str],
) -> Callable[[sqlite3.Row], dict[str, Any]]:
    """The presenter for one category/severity hold register.

    The stored-shape check list lives here once; each register
    binds it with its code field and label, field order,
    incoherent-row error, and its own cleaners.
    """

    def _present(row: sqlite3.Row) -> dict[str, Any]:
        """One stored hold, judged fail-closed before it is shown."""
        return present_checked(
            row,
            fields=fields,
            incoherent=incoherent,
            build_checks=lambda row: (
                (code_field, require_code(row[code_field], field=code_label)),
                ("category", clean_category(row["category"])),
                ("severity", clean_severity(row["severity"])),
                ("reason", clean_reason(row["reason"])),
                ("note", clean_note(row["note"])),
                ("review_by", clean_review_by(row["review_by"] or None)),
                ("release_note", clean_note(row["release_note"], field="release note")),
            ),
        )

    return _present


class HoldCleaners(NamedTuple):
    """One category/severity register's cleaners and presenter."""

    reason: Callable[[str], str]
    note: Callable[..., str]
    review_by: Callable[[str | None], str]
    id: Callable[[int], int]
    incoherent: Callable[[sqlite3.Row, str], DatabaseError]
    category: Callable[[str], str]
    severity: Callable[[str], str]
    present: Callable[[sqlite3.Row], dict[str, Any]]


def hold_cleaners(
    *,
    label: str,
    incoherent_label: str,
    categories: tuple[str, ...],
    code_field: str,
    code_label: str,
    fields: tuple[str, ...],
) -> HoldCleaners:
    """Bind every cleaner one category/severity register judges with.

    ``label`` is the register's short noun phrase (``"door hold"``):
    the reason, note, category, and severity field wordings and the
    hold-id wording all derive from it, exactly as each register
    spelled them. ``incoherent_label`` is the fuller phrase its
    incoherent-row errors carry.
    """
    clean_reason = reason_cleaner(f"{label} reason")
    clean_note = note_cleaner(f"{label} note")
    incoherent = incoherent_factory(incoherent_label)
    clean_category = choice_cleaner(categories, f"{label} category")
    clean_severity = choice_cleaner(SEVERITIES, f"{label} severity")
    return HoldCleaners(
        reason=clean_reason,
        note=clean_note,
        review_by=clean_review_by,
        id=id_cleaner(label),
        incoherent=incoherent,
        category=clean_category,
        severity=clean_severity,
        present=hold_presenter(
            code_field=code_field,
            code_label=code_label,
            fields=fields,
            incoherent=incoherent,
            clean_category=clean_category,
            clean_severity=clean_severity,
            clean_reason=clean_reason,
            clean_note=clean_note,
            clean_review_by=clean_review_by,
        ),
    )
