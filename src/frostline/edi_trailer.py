"""EDI 940 GE/IEA trailer validation.

Split from :mod:`frostline.edi_transaction` (which owns the ST..SE
transaction parsing) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline.edi_parse import _error
from frostline.edi_parse_envelope import _element, _Errors, _Segment


def _trailer_errors(
    segment: _Segment,
    *,
    parsed: dict[str, Any],
    group_control: str,
    transaction_count: int,
) -> _Errors:
    """GE/IEA count and control-number agreement with GS/ISA."""
    errors: _Errors = []
    if segment[1] == "GE":
        if _element(segment, 1) != str(transaction_count):
            errors.append(
                _error(
                    segment,
                    f"GE01 counts {_element(segment, 1)!r} transactions, "
                    f"file holds {transaction_count}",
                )
            )
        if group_control and _element(segment, 2) != group_control:
            errors.append(
                _error(
                    segment,
                    f"GE02 control {_element(segment, 2)!r} does not repeat GS06 {group_control!r}",
                )
            )
    else:
        if _element(segment, 1) != "1":
            errors.append(
                _error(segment, f"IEA01 counts {_element(segment, 1)!r} groups, profile holds 1")
            )
        if _element(segment, 2).lstrip("0") != parsed["control_number"].lstrip("0"):
            errors.append(
                _error(
                    segment,
                    f"IEA02 control {_element(segment, 2)!r} does not repeat "
                    f"ISA13 {parsed['control_number']!r}",
                )
            )
    return errors


def _trailer_segment(
    segment: _Segment,
    *,
    parsed: dict[str, Any],
    group_control: str,
    transaction_count: int,
    seen_ge: bool,
    seen_iea: bool,
    envelope_errors: _Errors,
) -> tuple[bool, bool]:
    """One GE/IEA trailer: order, duplicates, counts, controls."""
    if segment[1] == "GE" and seen_ge:
        envelope_errors.append(_error(segment, "second GE functional group trailer"))
    if segment[1] == "IEA" and seen_iea:
        envelope_errors.append(_error(segment, "second IEA interchange trailer"))
    if segment[1] == "IEA" and not seen_ge:
        envelope_errors.append(_error(segment, "IEA trailer before the GE trailer"))
    envelope_errors.extend(
        _trailer_errors(
            segment,
            parsed=parsed,
            group_control=group_control,
            transaction_count=transaction_count,
        )
    )
    return seen_ge or segment[1] == "GE", seen_iea or segment[1] == "IEA"
