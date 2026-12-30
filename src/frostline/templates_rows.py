"""Template register/version rows: lookup, placeholders, presentation.

Split from :mod:`frostline.templates_common` at the size seam: row
lookup, the stored-placeholder contract, and presentation live here,
along with the channel/status vocabularies and placeholder-name
grammar they judge rows against. ``templates_common`` re-exports
these names so callers see one module.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from frostline.db import fetch_one
from frostline.errors import DatabaseError, NotFoundError, ValidationError

__all__ = [
    "CHANNELS",
    "REGISTER_SELECT",
    "STATUSES",
    "VERSION_SELECT",
    "extract_placeholders",
    "present_register",
    "present_version",
    "stored_placeholders",
    "template_row",
    "version_row",
]

CHANNELS: tuple[str, ...] = ("email", "sms", "webhook")
STATUSES: tuple[str, ...] = ("active", "archived")

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

REGISTER_SELECT = (
    "SELECT id, key, channel, description, status, current_version, "
    "created_at, created_by, updated_at, updated_by FROM message_templates"
)
VERSION_SELECT = (
    "SELECT id, template_id, version, subject, body, placeholders, note, "
    "created_at, created_by FROM message_template_versions"
)


def extract_placeholders(text: str, *, field: str = "template text") -> list[str]:
    """Placeholder names in ``text``, in order of first appearance.

    ``{{`` and ``}}`` are literal braces. Anything else brace-shaped
    that is not a well-formed ``{name}`` is a validation error, so
    malformed wording is refused when it is saved.
    """
    if not isinstance(text, str):
        raise ValidationError(f"{field} must be text, got {text!r}")
    names: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        doubled = text[index + 1 : index + 2] == char
        if char in "{}" and doubled:
            index += 2
        elif char == "{":
            closing = text.find("}", index + 1)
            if closing == -1:
                raise ValidationError(f"{field} has an unclosed placeholder at position {index}")
            name = text[index + 1 : closing]
            if not _NAME_RE.fullmatch(name):
                raise ValidationError(
                    f"{field} placeholder {{{name}}} is not a valid name; use lowercase "
                    "letters, digits and underscores starting with a letter, "
                    "and '{{' for a literal brace"
                )
            if name not in names:
                names.append(name)
            index = closing + 1
        elif char == "}":
            raise ValidationError(
                f"{field} has a stray '}}' at position {index}; use '}}}}' for a literal brace"
            )
        else:
            index += 1
    return names


def template_row(conn: sqlite3.Connection, key: str, channel: str) -> sqlite3.Row:
    """The register row for ``key``/``channel``, or a typed not-found."""
    row = fetch_one(
        conn,
        f"{REGISTER_SELECT} WHERE key = ? COLLATE NOCASE AND channel = ?",
        (key, channel),
    )
    if row is None:
        raise NotFoundError("message template", f"{key}/{channel}")
    return row


def version_row(conn: sqlite3.Connection, template_id: int, version: int) -> sqlite3.Row:
    """One saved wording, or a typed not-found."""
    row = fetch_one(
        conn,
        f"{VERSION_SELECT} WHERE template_id = ? AND version = ?",
        (template_id, version),
    )
    if row is None:
        raise NotFoundError("message template version", version)
    return row


def stored_placeholders(row: sqlite3.Row) -> list[str]:
    """The placeholder contract of a stored version, judged fail-closed.

    The stored JSON list must be exactly the placeholders the stored
    subject and body parse to, in order, without duplicates. A row
    that disagrees (hand-edited, half-restored) is corrupt: judging
    render variables against it would either refuse the right
    variables or crash on a name nobody declared.
    """
    subject, body, raw = row["subject"], row["body"], row["placeholders"]
    parsed: object = None
    expected: list[str] | None = None
    if isinstance(subject, str) and isinstance(body, str) and isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            expected = extract_placeholders(subject, field="subject")
            for name in extract_placeholders(body, field="body"):
                if name not in expected:
                    expected.append(name)
        except (ValueError, ValidationError):
            parsed = expected = None
    if (
        not isinstance(parsed, list)
        or not all(isinstance(name, str) and _NAME_RE.fullmatch(name) for name in parsed)
        or parsed != expected
    ):
        raise DatabaseError(
            f"message template version {row['id']} is incoherent; refusing to judge it"
        )
    return parsed


def present_register(row: sqlite3.Row) -> dict[str, Any]:
    """A register row as the dict every service result carries."""
    if (
        row["channel"] not in CHANNELS
        or row["status"] not in STATUSES
        or not isinstance(row["current_version"], int)
        or int(row["current_version"]) < 1
    ):
        raise DatabaseError(f"message template row {row['id']} is incoherent; refusing to judge it")
    return {
        "id": int(row["id"]),
        "key": str(row["key"]),
        "channel": str(row["channel"]),
        "description": str(row["description"]),
        "status": str(row["status"]),
        "current_version": int(row["current_version"]),
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def present_version(row: sqlite3.Row, *, current_version: int) -> dict[str, Any]:
    """A version row as a dict, marking whether it is the current one."""
    return {
        "version": int(row["version"]),
        "subject": str(row["subject"]),
        "body": str(row["body"]),
        "placeholders": stored_placeholders(row),
        "note": str(row["note"]),
        "is_current": int(row["version"]) == current_version,
        "created_at": str(row["created_at"]),
        "created_by": str(row["created_by"]),
    }
