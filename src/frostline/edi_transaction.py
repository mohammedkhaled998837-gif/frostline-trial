"""EDI 940 transaction parsing: ST..SE into order specs.

Split from :mod:`frostline.edi_parse` (which owns the envelope and
segment handlers) so each module stays reviewable. Only an unusable
envelope raises; per-transaction problems are reported as segment
errors so the file can be staged and inspected.
"""

from __future__ import annotations

from typing import Any

from frostline.edi_parse import (
    _HANDLERS,
    MAX_TRANSACTIONS,
    _element,
    _error,
    _Errors,
    _parse_isa,
    _Segment,
    _segments,
)
from frostline.errors import ValidationError


def _parse_transaction(segments: list[_Segment], control: str) -> tuple[dict[str, Any], _Errors]:
    """Parse one ST..SE transaction into an order spec plus errors."""
    spec: dict[str, Any] = {
        "transaction_control": control,
        "reference": "",
        "customer_code": "",
        "requested_ship_at": "",
        "carrier": "",
        "note_parts": [],
        "lines": [],
        "_reference_segment": segments[0],
        "_customer_segment": segments[0],
        "_seen_lx": set(),
    }
    errors: _Errors = []
    for segment in segments[1:-1]:
        handler = _HANDLERS.get(segment[1])
        if handler is None:
            errors.append(
                _error(segment, f"segment {segment[1]} is not part of the Frostline 940 profile")
            )
        else:
            handler(segment, spec, errors)
    spec.pop("_open_line", None)
    spec.pop("_seen_lx", None)
    if not spec["reference"]:
        errors.append(_error(segments[0], "transaction has no W05 order reference"))
    if not spec["customer_code"]:
        errors.append(_error(segments[0], "transaction has no depositor N1 customer code"))
    if not spec["lines"]:
        errors.append(_error(segments[0], "transaction has no W01 order lines"))
    spec["note"] = "; ".join(spec.pop("note_parts"))
    return spec, errors


def _transaction_at(
    segments: list[_Segment], index: int
) -> tuple[dict[str, Any] | None, int, _Errors]:
    """Parse the ST transaction at ``index``; return it and the next index."""
    segment = segments[index]
    end = index + 1
    while end < len(segments) and segments[end][1] != "SE":
        end += 1
    if end >= len(segments):
        return None, len(segments), [_error(segment, "ST transaction has no closing SE")]
    body = segments[index : end + 1]
    control = _element(segment, 2)
    spec, errors = _parse_transaction(body, control)
    if _element(segment, 1) != "940":
        errors.insert(
            0, _error(segment, f"ST01 transaction set {_element(segment, 1)!r} is not 940")
        )
    se = segments[end]
    if _element(se, 1) != str(len(body)):
        errors.append(
            _error(se, f"SE01 counts {_element(se, 1)!r} segments, transaction holds {len(body)}")
        )
    if _element(se, 2) != control:
        errors.append(
            _error(se, f"SE02 control {_element(se, 2)!r} does not repeat ST02 {control!r}")
        )
    return {"control": control, "order": spec, "errors": errors}, end + 1, []


def _st_segment(
    segments: list[_Segment],
    index: int,
    *,
    after_trailer: bool,
    seen_controls: set[str],
    transactions: list[dict[str, Any]],
    envelope_errors: _Errors,
) -> int:
    """One ST transaction: trailer order, duplicate control, cap."""
    segment = segments[index]
    transaction, next_index, errors = _transaction_at(segments, index)
    envelope_errors.extend(errors)
    if after_trailer:
        envelope_errors.append(_error(segment, "ST transaction after the GE/IEA trailer"))
    if transaction is not None:
        if transaction["control"] in seen_controls:
            transaction["errors"].append(
                _error(segment, f"duplicate ST02 control {transaction['control']!r} in one file")
            )
        seen_controls.add(transaction["control"])
        transactions.append(transaction)
        if len(transactions) > MAX_TRANSACTIONS:
            raise ValidationError(f"EDI file exceeds {MAX_TRANSACTIONS} transactions")
    return next_index


def parse_940(text: str) -> dict[str, Any]:
    """Parse a 940 file into envelope, order specs, and segment errors.

    Only an unusable envelope (no ISA, no sender, no control number)
    raises; everything else is reported in ``envelope_errors`` or the
    per-transaction ``errors`` so the file can be staged and inspected.
    """
    segments = _segments(text)
    parsed = _parse_isa(segments[0])
    envelope_errors: _Errors = []
    transactions: list[dict[str, Any]] = []
    group_control = ""
    index = 1
    if index < len(segments) and segments[index][1] == "GS":
        gs = segments[index]
        if _element(gs, 1).upper() != "OW":
            envelope_errors.append(
                _error(gs, f"GS01 functional id {_element(gs, 1)!r} is not OW (940)")
            )
        group_control = _element(gs, 6)
        index += 1
    else:
        envelope_errors.append(_error(segments[0], "missing GS functional group header"))
    seen_controls: set[str] = set()
    seen_ge = False
    seen_iea = False
    while index < len(segments):
        segment = segments[index]
        if segment[1] == "ST":
            index = _st_segment(
                segments,
                index,
                after_trailer=seen_ge or seen_iea,
                seen_controls=seen_controls,
                transactions=transactions,
                envelope_errors=envelope_errors,
            )
        elif segment[1] in ("GE", "IEA"):
            seen_ge, seen_iea = _trailer_segment(
                segment,
                parsed=parsed,
                group_control=group_control,
                transaction_count=len(transactions),
                seen_ge=seen_ge,
                seen_iea=seen_iea,
                envelope_errors=envelope_errors,
            )
            index += 1
        else:
            envelope_errors.append(_error(segment, f"segment {segment[1]} outside a transaction"))
            index += 1
    tags = [segment[1] for segment in segments]
    if "GE" not in tags:
        envelope_errors.append(_error(segments[-1], "missing GE functional group trailer"))
    if "IEA" not in tags:
        envelope_errors.append(_error(segments[-1], "missing IEA interchange trailer"))
    if not transactions:
        envelope_errors.append(_error(segments[0], "file holds no 940 transactions"))
    parsed.update(
        {
            "segment_count": len(segments),
            "transactions": transactions,
            "envelope_errors": envelope_errors,
        }
    )
    return parsed


# GE/IEA trailer validation lives in ``edi_trailer`` (split for size);
# re-exported here so existing imports are unchanged.
from frostline.edi_trailer import _trailer_errors, _trailer_segment  # noqa: E402,F401
