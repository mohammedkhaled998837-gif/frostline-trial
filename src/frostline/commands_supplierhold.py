"""CLI group: the supplier quality-hold register.

Examples:
    frostline supplier-holds place GLOVE-CO "Nitrile gloves split on arrival" \
        --category contamination --severity critical --review-by 2027-01-15
    frostline supplier-holds list --status active
    frostline supplier-holds show 1
    frostline supplier-holds update 1 --review-by 2027-01-20
    frostline supplier-holds check GLOVE-CO
    frostline supplier-holds release 1 --note "Replacement batch passed inspection"

One hold per supplier is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0 while
the supplier is clear and 1 while a hold is active, so scripts
can gate ordering on it. Releasing keeps the row for history.
"""

from __future__ import annotations

from typing import Any

from frostline import supplierhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="supplier-holds",
        group_help="supplier quality-hold register",
        key="supplier",
        key_help="supplier code, e.g. GLOVE-CO",
        code_column="supplier_code",
        place_hold=supplierhold.place_hold,
        list_holds=supplierhold.list_holds,
        get_hold=supplierhold.get_hold,
        update_hold=supplierhold.update_hold,
        release_hold=supplierhold.release_hold,
        check_hold=supplierhold.check_supplier_hold,
        categories=supplierhold.CATEGORIES,
        severities=supplierhold.SEVERITIES,
        statuses=supplierhold.STATUSES,
        default_category="quality",
        place_help="place a quality hold on a supplier",
        reason_help='why, e.g. "Nitrile gloves split on arrival"',
        list_help="list supplier quality holds, newest first",
        list_key_help="only this supplier code",
        show_help="show one supplier quality hold",
        hold_id_help="supplier quality hold id",
        update_help="reword an active supplier quality hold",
        check_help="is the supplier on quality hold? (exit 1 if so)",
        release_help="release a quality hold, keeping its history",
        release_note_help='why it was released, e.g. "Replacement batch passed inspection"',
    )
