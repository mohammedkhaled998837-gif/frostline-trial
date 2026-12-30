"""EDI 940 envelope and segment splitting.

Split from :mod:`frostline.edi_parse` (which owns the segment
handlers) so each module stays reviewable. This module turns file
text into segments and validates the ISA envelope; ``edi_parse``
re-exports these names so existing imports are unchanged.
"""

from __future__ import annotations

from typing import Any

from frostline.errors import ValidationError
from frostline.timeutil import parse_date

# A depositor file is orders, not a data dump: caps keep a hostile or
# runaway file from exhausting memory or staging unbounded rows.
MAX_TEXT_CHARS = 2_000_000
MAX_SEGMENTS = 20_000
_Segment = tuple[int, str, list[str], str]
_Errors = list[dict[str, Any]]


def _ascii_digits(value: str) -> bool:
    """True for non-empty ASCII digits only (``str.isdigit`` accepts
    Unicode lookalikes that int() would silently fold)."""
    return bool(value) and value.isascii() and value.isdigit()


def _segments(text: str) -> list[_Segment]:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("EDI file is empty")
    if len(text) > MAX_TEXT_CHARS:
        raise ValidationError(f"EDI file exceeds {MAX_TEXT_CHARS} characters")
    if any((ord(char) < 32 and char not in "\t\r\n") or ord(char) == 127 for char in text):
        raise ValidationError("EDI file contains control characters")
    segments: list[_Segment] = []
    for chunk in text.lstrip("\ufeff").split("~"):
        raw = chunk.strip()
        if not raw:
            continue
        elements = [element.strip() for element in raw.split("*")]
        tag = elements[0].upper()
        elements[0] = tag
        segments.append((len(segments) + 1, tag, elements, raw))
    if not segments:
        raise ValidationError("EDI file holds no segments")
    if len(segments) > MAX_SEGMENTS:
        raise ValidationError(f"EDI file exceeds {MAX_SEGMENTS} segments")
    return segments


def _element(segment: _Segment, position: int) -> str:
    elements = segment[2]
    return elements[position] if position < len(elements) else ""


def _parse_isa(segment: _Segment) -> dict[str, Any]:
    if segment[1] != "ISA":
        raise ValidationError(
            f"EDI file must start with an ISA segment, got {segment[1]!r} at segment {segment[0]}"
        )
    sender = _element(segment, 6)
    receiver = _element(segment, 8)
    control = _element(segment, 13)
    for field, value in (("ISA06 sender id", sender), ("ISA08 receiver id", receiver)):
        if value and (
            len(value) > 15 or not value.isascii() or any(char.isspace() for char in value)
        ):
            raise ValidationError(f"{field} must be 1-15 ASCII characters without spaces")
    if not sender:
        raise ValidationError("ISA06 sender id must not be empty")
    if not _ascii_digits(control) or len(control) > 9:
        raise ValidationError(
            f"ISA13 interchange control number must be 1-9 digits, got {control!r}"
        )
    raw_date, raw_time = _element(segment, 9), _element(segment, 10)
    interchange_at = ""
    if raw_date or raw_time:
        if (
            len(raw_date) != 6
            or not _ascii_digits(raw_date)
            or len(raw_time) != 4
            or not _ascii_digits(raw_time)
        ):
            raise ValidationError(
                f"ISA09/ISA10 must be YYMMDD and HHMM, got {raw_date!r} {raw_time!r}"
            )
        day = parse_date(f"20{raw_date[:2]}-{raw_date[2:4]}-{raw_date[4:]}", field="ISA09 date")
        hour, minute = int(raw_time[:2]), int(raw_time[2:])
        if hour > 23 or minute > 59:
            raise ValidationError(f"ISA10 time {raw_time!r} is not a time of day")
        interchange_at = f"{day.isoformat()}T{hour:02d}:{minute:02d}:00Z"
    return {
        "sender_id": sender,
        "receiver_id": receiver,
        "control_number": control,
        "interchange_at": interchange_at,
    }
