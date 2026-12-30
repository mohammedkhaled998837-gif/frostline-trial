"""Cleaning and stored-row judgement for the address book.

Every value a contact carries is cleaned here at the boundary, and
rows read back are judged against the same canonical shapes: a
hand-edited or half-restored contact fails closed with a typed
error instead of presenting corrupt channels as reachable.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from typing import Any

from frostline.errors import DatabaseError, ValidationError
from frostline.timeutil import format_ts, parse_ts
from frostline.validation import actor_name, optional_text, require_email
from frostline.validation import refuse_folding_lookalikes as _refuse_folding
from frostline.validation import refuse_hostile_text as _shared_refuse_hostile_text

KINDS = ("customer", "supplier", "carrier", "other")
STATUSES = ("active", "archived")
MAX_CHANNELS = 10
MAX_TAGS = 20

_TAG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_PHONE_NOISE = re.compile(r"[\s().\-]+")


def refuse_hostile_text(text: str, *, field: str, multiline: bool = False) -> None:
    # Contact text is identity-bearing, so invisible padding goes too.
    _shared_refuse_hostile_text(text, field=field, multiline=multiline, refuse_invisible=True)


def clean_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"contact name must be text, got {value!r}")
    refuse_hostile_text(value, field="contact name")
    _refuse_folding(value, field="contact name")
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > 120:
        raise ValidationError("contact name must be 1-120 characters")
    return cleaned


def clean_email(value: str) -> str:
    if isinstance(value, str):
        refuse_hostile_text(value, field="email")
        if not value.strip().isascii():
            raise ValidationError(f"email must be one ASCII address, got {value!r}")
        if "," in value:
            raise ValidationError(f"email must be one address, got {value!r}")
    cleaned = require_email(value, field="email")
    local, _, domain = cleaned.partition("@")
    labels = domain.split(".")
    if (
        len(cleaned) > 254
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or any(not label or label.startswith("-") or label.endswith("-") for label in labels)
    ):
        raise ValidationError(f"email must be one address, got {value!r}")
    return cleaned


def clean_phone(value: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"phone must be text, got {value!r}")
    stripped = value.strip()
    international = stripped.startswith("+")
    body = stripped[1:] if international else stripped
    # Formatting noise may separate digit groups, never lead or
    # trail them: "-2010..." is a signed number, not a phone.
    if (
        not body
        or not (body[0].isdigit() or body[0] in "( ")
        or not (body[-1].isdigit() or body[-1] == ")")
        or "+" in body
    ):
        raise ValidationError(
            f"phone must be 7-15 digits with an optional leading +, got {value!r}"
        )
    digits = _PHONE_NOISE.sub("", body)
    if not digits.isascii() or not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise ValidationError(
            f"phone must be 7-15 digits with an optional leading +, got {value!r}"
        )
    return f"+{digits}" if international else digits


def clean_channels(values: Sequence[str] | None, method_type: str) -> list[str]:
    """Clean one channel list: deduped in order, bounded, typed."""
    if values is None:
        return []
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ValidationError(f"{method_type}s must be a list of values, got {values!r}")
    clean = clean_email if method_type == "email" else clean_phone
    cleaned = list(dict.fromkeys(clean(value) for value in values))
    if len(cleaned) > MAX_CHANNELS:
        raise ValidationError(f"a contact may have at most {MAX_CHANNELS} {method_type}s")
    return cleaned


def clean_tags(values: Sequence[str] | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ValidationError(f"tags must be a list of labels, got {values!r}")
    cleaned: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ValidationError(f"tag must be text, got {value!r}")
        # ASCII as typed, not as folded: a Kelvin sign must not
        # canonicalise onto the "k" tag somebody else carries.
        tag = value.strip()
        if not tag.isascii() or not _TAG_RE.fullmatch(tag.lower()):
            raise ValidationError(
                f"tag must be a lowercase label like 'night-shift', got {value!r}"
            )
        lowered = tag.lower()
        if lowered not in cleaned:
            cleaned.append(lowered)
    if len(cleaned) > MAX_TAGS:
        raise ValidationError(f"a contact may have at most {MAX_TAGS} tags")
    return sorted(cleaned)


def clean_organisation(value: str | None) -> str:
    cleaned = optional_text(value, field="organisation", max_length=200)
    refuse_hostile_text(cleaned, field="organisation")
    return cleaned


def clean_notes(value: str | None) -> str:
    cleaned = optional_text(value, field="notes", max_length=2000)
    refuse_hostile_text(cleaned, field="notes", multiline=True)
    return cleaned


def clean_actor(actor: str | None) -> str:
    cleaned = actor_name(actor)
    refuse_hostile_text(cleaned, field="actor")
    return cleaned


def require_channel(emails: list[str], phones: list[str]) -> None:
    if not emails and not phones:
        raise ValidationError("a contact needs at least one email or phone")


def _incoherent(row: sqlite3.Row) -> DatabaseError:
    return DatabaseError(f"contact row {row['id']} is incoherent; refusing to judge it")


def _canonical(cleaner: Any, value: object, row: sqlite3.Row) -> str:
    if not isinstance(value, str):
        raise _incoherent(row)
    try:
        cleaned = cleaner(value)
    except ValidationError:
        raise _incoherent(row) from None
    if cleaned != value:
        raise _incoherent(row)
    return str(cleaned)


def judge_stored(
    row: sqlite3.Row,
    channels: dict[str, list[tuple[int, object]]],
    tags: list[object],
) -> tuple[list[str], list[str], list[str]]:
    """Judge a stored contact fail-closed; return its channels/tags.

    ``channels`` maps method type to (position, value) pairs. The
    stored shapes must be exactly what the cleaners would have
    written: canonical values, contiguous positions (the first of
    each type is the primary), bounded lists, at least one channel.
    """
    if (
        not isinstance(row["id"], int)
        or isinstance(row["id"], bool)
        or row["kind"] not in KINDS
        or row["status"] not in STATUSES
    ):
        raise _incoherent(row)
    _canonical(clean_name, row["name"], row)
    _canonical(clean_organisation, row["organisation"], row)
    _canonical(clean_notes, row["notes"], row)
    for field in ("created_at", "updated_at"):
        stamp = row[field]
        try:
            parsed = parse_ts(stamp) if isinstance(stamp, str) else None
        except ValidationError:
            parsed = None
        if parsed is None or format_ts(parsed) != stamp:
            raise _incoherent(row)
    if not isinstance(row["created_by"], str) or not isinstance(row["updated_by"], str):
        raise _incoherent(row)
    judged: dict[str, list[str]] = {}
    for method_type, cleaner in (("email", clean_email), ("phone", clean_phone)):
        pairs = channels[method_type]
        if [position for position, _ in pairs] != list(range(len(pairs))):
            raise _incoherent(row)
        values = [_canonical(cleaner, value, row) for _, value in pairs]
        if len(values) != len(set(values)) or len(values) > MAX_CHANNELS:
            raise _incoherent(row)
        judged[method_type] = values
    if not judged["email"] and not judged["phone"]:
        raise _incoherent(row)
    judged_tags = [_canonical(lambda tag: clean_tags([tag])[0], tag, row) for tag in tags]
    if judged_tags != sorted(set(judged_tags)) or len(judged_tags) > MAX_TAGS:
        raise _incoherent(row)
    return judged["email"], judged["phone"], judged_tags
