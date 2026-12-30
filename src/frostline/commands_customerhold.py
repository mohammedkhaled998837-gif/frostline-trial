"""CLI group: the customer hold register.

Examples:
    frostline customer-holds place ACME "Export licence under review" \
        --category compliance --severity critical --review-by 2027-01-15
    frostline customer-holds list --status active
    frostline customer-holds show 1
    frostline customer-holds update 1 --review-by 2027-01-20
    frostline customer-holds check ACME
    frostline customer-holds release 1 --note "Licence confirmed in date"

One hold per customer is active at a time; placing a second is
refused naming the hold already in force. ``check`` exits 0
while the customer is clear and 1 while a hold is active, so
scripts can gate serving on it. Releasing keeps the row for
history.
"""

from __future__ import annotations

from typing import Any

from frostline import customerhold
from frostline.holds_cli import register_hold_group


def register(subparsers: Any) -> None:
    register_hold_group(
        subparsers,
        group_name="customer-holds",
        group_help="customer hold register",
        key="customer",
        key_help="customer code, e.g. ACME",
        code_column="customer_code",
        place_hold=customerhold.place_hold,
        list_holds=customerhold.list_holds,
        get_hold=customerhold.get_hold,
        update_hold=customerhold.update_hold,
        release_hold=customerhold.release_hold,
        check_hold=customerhold.check_customer_hold,
        categories=customerhold.CATEGORIES,
        severities=customerhold.SEVERITIES,
        statuses=customerhold.STATUSES,
        default_category="compliance",
        place_help="place a hold on a customer",
        reason_help='why, e.g. "Export licence under review"',
        list_help="list customer holds, newest first",
        list_key_help="only this customer code",
        show_help="show one customer hold",
        hold_id_help="customer hold id",
        update_help="reword an active customer hold",
        check_help="is the customer on hold? (exit 1 if so)",
        release_help="release a hold, keeping its history",
        release_note_help='why it was released, e.g. "Licence confirmed in date"',
    )
