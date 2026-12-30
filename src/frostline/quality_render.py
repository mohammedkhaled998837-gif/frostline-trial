"""Human rendering for quality CLI documents.

Checklists, inspections, and nonconformances print as a header record
plus a computed table (item ranges, per-item outcomes, corrective
actions) that the generic document emitter cannot express, so those
views live here; JSON always carries the whole payload unchanged.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from typing import Any

from frostline.errors import ValidationError
from frostline.render import emit, print_record, print_table


def parse_milli(text: str | None, *, field: str) -> int | None:
    """Parse an operator decimal into exact integer milli-units."""
    if text is None:
        return None
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        raise ValidationError(f"{field} must be a number like -18.5, got {text!r}") from None
    if not value.is_finite() or value.as_tuple().exponent < -3:  # type: ignore[operator]
        raise ValidationError(f"{field} supports at most three decimal places, got {text!r}")
    return int(value * 1000)


def emit_checklist(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record({k: v for k, v in payload.items() if k != "items"})
    if payload["items"]:
        print_table(
            ["#", "prompt", "type", "range (milli)", "unit", "on fail", "required"],
            [
                [
                    item["position"],
                    item["prompt"],
                    item["check_type"],
                    f"{item['min_milli']}..{item['max_milli']}"
                    if item["check_type"] == "numeric"
                    else "",
                    item["unit"],
                    item["severity_on_fail"],
                    "yes" if item["required"] else "no",
                ]
                for item in payload["items"]
            ],
        )
    return 0


def emit_inspection(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    if args.json:
        emit(payload, as_json=True)
        return 0
    header = {
        k: v for k, v in payload.items() if k not in ("items", "results", "unanswered_required")
    }
    print_record(header)
    outcomes = {result["item_id"]: result for result in payload["results"]}
    print_table(
        ["#", "prompt", "type", "outcome", "measured (milli)", "observed"],
        [
            [
                item["position"],
                item["prompt"],
                item["check_type"],
                outcomes[item["id"]]["outcome"] if item["id"] in outcomes else "-",
                outcomes[item["id"]]["measured_milli"] if item["id"] in outcomes else "",
                outcomes[item["id"]]["observed"] if item["id"] in outcomes else "",
            ]
            for item in payload["items"]
        ],
    )
    if payload["unanswered_required"]:
        print(f"unanswered required items: {payload['unanswered_required']}")  # noqa: T201
    if payload.get("raised_ncr_ids"):
        print(f"nonconformances raised: {payload['raised_ncr_ids']}")  # noqa: T201
    return 0


def emit_ncr(args: argparse.Namespace, payload: dict[str, Any]) -> int:
    if args.json:
        emit(payload, as_json=True)
        return 0
    print_record({k: v for k, v in payload.items() if k != "actions"})
    if payload["actions"]:
        print_table(
            ["id", "title", "owner", "due", "status"],
            [
                [a["id"], a["title"], a["owner"], a["due_date"], a["status"]]
                for a in payload["actions"]
            ],
        )
    return 0
