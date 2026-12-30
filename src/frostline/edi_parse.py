"""Parser for the Frostline EDI 940 profile.

Split from :mod:`frostline.edi` (which owns staging and applying)
so each module stays reviewable; the envelope and segment splitting
live in :mod:`frostline.edi_parse_envelope`. The segment format and profile
rules are documented on :mod:`frostline.edi`; this module turns
file text into an envelope, per-transaction order specs, and
per-segment errors without touching the database. Only an unusable
envelope (no ISA, no sender, no control number) raises
:class:`~frostline.errors.ValidationError`; everything else is
reported so the file can be staged and inspected.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from frostline.errors import ValidationError
from frostline.timeutil import parse_date

MAX_LINE_QTY = 1_000_000_000
MAX_TRANSACTIONS = 1_000


def _error(segment: _Segment, message: str) -> dict[str, Any]:
    index, tag, _elements, raw = segment
    return {
        "segment_index": index,
        "segment_tag": tag,
        "segment": raw[:500],
        "message": message,
    }


def _edi_day(raw: str) -> date | None:
    if len(raw) != 8 or not _ascii_digits(raw):
        return None
    try:
        return parse_date(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}", field="date")
    except ValidationError:
        return None


def _handle_w05(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    if spec["reference"]:
        errors.append(_error(segment, "second W05 in one transaction"))
    elif _element(segment, 1).upper() != "N":
        errors.append(
            _error(
                segment,
                f"W05 reporting code {_element(segment, 1)!r} is not supported; only N (new order)",
            )
        )
    elif not _element(segment, 2):
        errors.append(_error(segment, "W05 order reference must not be empty"))
    else:
        spec["reference"] = _element(segment, 2)
        spec["_reference_segment"] = segment


def _handle_n1(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    qualifier = _element(segment, 1).upper()
    if qualifier == "DE":
        if _element(segment, 3) != "92" or not _element(segment, 4):
            errors.append(_error(segment, "depositor N1 must carry the customer code as N103=92"))
        elif spec["customer_code"]:
            errors.append(_error(segment, "second depositor N1 in one transaction"))
        else:
            spec["customer_code"] = _element(segment, 4)
            spec["_customer_segment"] = segment
    elif qualifier == "ST":
        name, code = _element(segment, 2), _element(segment, 4)
        label = " ".join(part for part in (name, f"({code})" if code else "") if part)
        if label:
            spec["note_parts"].append(f"Ship to {label}")
    else:
        errors.append(_error(segment, f"N1 entity qualifier {qualifier!r} is not supported"))


def _handle_g62(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    day = _edi_day(_element(segment, 2))
    if _element(segment, 1) != "10":
        errors.append(
            _error(segment, f"G62 qualifier {_element(segment, 1)!r} is not supported; use 10")
        )
    elif day is None:
        errors.append(
            _error(
                segment,
                f"G62 requested ship date must be YYYYMMDD, got {_element(segment, 2)!r}",
            )
        )
    else:
        spec["requested_ship_at"] = f"{day.isoformat()}T00:00:00Z"


def _handle_reference(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    """N9 purchase-order reference, NTE note text, W27 carrier."""
    if segment[1] == "N9":
        if _element(segment, 1).upper() == "PO" and _element(segment, 2):
            spec["note_parts"].append(f"PO {_element(segment, 2)}")
        else:
            errors.append(_error(segment, "only N9*PO*<purchase order> references are supported"))
    elif segment[1] == "NTE":
        if _element(segment, 2):
            spec["note_parts"].append(_element(segment, 2))
    elif _element(segment, 2):
        spec["carrier"] = _element(segment, 2)
    else:
        errors.append(_error(segment, "W27 carrier code must not be empty"))


def _handle_lx(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    raw = _element(segment, 1)
    seen: set[int] = spec["_seen_lx"]
    if not _ascii_digits(raw) or len(raw) > 9 or int(raw) < 1:
        errors.append(_error(segment, f"LX line number must be positive, got {raw!r}"))
    elif int(raw) in seen:
        errors.append(_error(segment, f"duplicate LX line number {raw}"))
    else:
        seen.add(int(raw))
        spec["_open_line"] = int(raw)


def _handle_w01(segment: _Segment, spec: dict[str, Any], errors: _Errors) -> None:
    line_number = spec.pop("_open_line", None)
    if line_number is None:
        errors.append(_error(segment, "W01 without a preceding LX line number"))
        return
    qty_raw, uom = _element(segment, 1), _element(segment, 2).upper() or "CA"
    qualifier, sku = _element(segment, 3).upper(), _element(segment, 4)
    if not _ascii_digits(qty_raw) or len(qty_raw) > 10 or not 1 <= int(qty_raw) <= MAX_LINE_QTY:
        errors.append(
            _error(segment, f"W01 quantity must be 1-{MAX_LINE_QTY} whole units, got {qty_raw!r}")
        )
        return
    if qualifier not in ("SK", "VN"):
        errors.append(_error(segment, f"W01 product qualifier must be SK or VN, got {qualifier!r}"))
        return
    if not sku:
        errors.append(_error(segment, "W01 product id (SKU) must not be empty"))
        return
    if len(uom) > 4 or not uom.isalpha():
        errors.append(_error(segment, f"W01 unit of measure {uom!r} is not a UOM code"))
        return
    spec["lines"].append(
        {
            "line_number": line_number,
            "sku": sku,
            "qty_units": int(qty_raw),
            "uom": uom,
            "segment_index": segment[0],
        }
    )


_HANDLERS = {
    "W05": _handle_w05,
    "N1": _handle_n1,
    "G62": _handle_g62,
    "N9": _handle_reference,
    "NTE": _handle_reference,
    "W27": _handle_reference,
    "LX": _handle_lx,
    "W01": _handle_w01,
}


# Envelope and segment splitting live in edi_parse_envelope (split
# for size); re-exported here so existing imports are unchanged.
# The import sits at the bottom, beside the transaction import.
from frostline.edi_parse_envelope import MAX_SEGMENTS as MAX_SEGMENTS  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import MAX_TEXT_CHARS as MAX_TEXT_CHARS  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import _ascii_digits  # noqa: E402
from frostline.edi_parse_envelope import _element as _element  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import _Errors as _Errors  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import _parse_isa as _parse_isa  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import _Segment as _Segment  # noqa: E402, PLC0414
from frostline.edi_parse_envelope import _segments as _segments  # noqa: E402, PLC0414
from frostline.edi_transaction import parse_940  # noqa: E402

__all__ = [
    "MAX_LINE_QTY",
    "MAX_SEGMENTS",
    "MAX_TEXT_CHARS",
    "MAX_TRANSACTIONS",
    "parse_940",
]
