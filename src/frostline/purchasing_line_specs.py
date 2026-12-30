"""Line-spec parsing for the purchasing CLI.

Split from :mod:`frostline.commands_purchasing` (which owns the leaf
handlers) so each module stays reviewable. Specs: order lines are
``ITEM:QTY:UNIT_CENTS``; receipt lines are
``LINE_NO:RECEIVED[:REJECTED]``; invoice lines are
``LINE_NO:QTY:UNIT_CENTS`` (``0:QTY:UNIT_CENTS`` for a charge that
matches no ordered line, such as freight).
"""

from __future__ import annotations

from typing import Any

from frostline.errors import ValidationError


def _parse_int(text: str, *, spec: str, field: str) -> int:
    if not text.isascii() or not text.isdigit():
        raise ValidationError(f"line spec {spec!r}: {field} must be a whole number, got {text!r}")
    return int(text)


def _order_lines(specs: list[str] | None) -> list[dict[str, Any]]:
    lines = []
    for spec in specs or []:
        parts = spec.split(":")
        if len(parts) != 3:
            raise ValidationError(f"order line spec must be ITEM:QTY:UNIT_CENTS, got {spec!r}")
        item, qty, unit = parts
        lines.append(
            {
                "item_code": item,
                "qty": _parse_int(qty, spec=spec, field="qty"),
                "unit_cents": _parse_int(unit, spec=spec, field="unit_cents"),
            }
        )
    return lines


def _receipt_lines(specs: list[str]) -> list[dict[str, Any]]:
    lines = []
    for spec in specs:
        parts = spec.split(":")
        if len(parts) not in (2, 3):
            raise ValidationError(
                f"receipt line spec must be LINE_NO:RECEIVED[:REJECTED], got {spec!r}"
            )
        lines.append(
            {
                "line_no": _parse_int(parts[0], spec=spec, field="line_no"),
                "qty_received": _parse_int(parts[1], spec=spec, field="qty_received"),
                "qty_rejected": _parse_int(parts[2], spec=spec, field="qty_rejected")
                if len(parts) == 3
                else 0,
            }
        )
    return lines


def _invoice_lines(specs: list[str]) -> list[dict[str, Any]]:
    lines = []
    for spec in specs:
        parts = spec.split(":")
        if len(parts) != 3:
            raise ValidationError(f"invoice line spec must be LINE_NO:QTY:UNIT_CENTS, got {spec!r}")
        line_no, qty, unit = parts
        lines.append(
            {
                "line_no": None
                if line_no == "0"
                else _parse_int(line_no, spec=spec, field="line_no"),
                "qty": _parse_int(qty, spec=spec, field="qty"),
                "unit_cents": _parse_int(unit, spec=spec, field="unit_cents"),
            }
        )
    return lines
