"""CLI registration for the purchasing group leaves.

Split from :mod:`frostline.commands_purchasing` (which owns the leaf
handlers) so each module stays reviewable.
"""

from __future__ import annotations

from typing import Any

from frostline import purchasing
from frostline.command_common import group, leaf
from frostline.commands_purchasing import (
    _invoice_list,
    _invoice_pay,
    _invoice_record,
    _invoice_show,
    _invoice_void,
    _po_add_line,
    _po_approve,
    _po_cancel,
    _po_create,
    _po_list,
    _po_receive,
    _po_remove_line,
    _po_show,
    _supplier_add,
    _supplier_list,
    _supplier_show,
    _supplier_status,
)


def _register_suppliers(leaves: Any) -> None:
    sub = group(leaves, "supplier", "supplier registry")
    add = leaf(sub, "add", "register a supplier", _supplier_add)
    add.add_argument("code")
    add.add_argument("name")
    add.add_argument("--email")
    add.add_argument("--terms", type=int, default=30, help="payment terms in days")
    add.add_argument("--note", default="")
    listing = leaf(sub, "list", "list suppliers", _supplier_list)
    listing.add_argument("--status", choices=purchasing.SUPPLIER_STATUSES)
    listing.add_argument("--search")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a supplier", _supplier_show)
    show.add_argument("code")
    status = leaf(sub, "status", "close or reopen a supplier", _supplier_status)
    status.add_argument("code")
    status.add_argument("status", choices=purchasing.SUPPLIER_STATUSES)


def _register_orders(leaves: Any) -> None:
    sub = group(leaves, "po", "purchase orders")
    create = leaf(sub, "create", "draft a purchase order", _po_create)
    create.add_argument("supplier")
    create.add_argument(
        "--line", action="append", metavar="ITEM:QTY:UNIT_CENTS", help="order line, repeatable"
    )
    create.add_argument("--expected", help="expected delivery date, YYYY-MM-DD")
    create.add_argument("--note", default="")
    listing = leaf(sub, "list", "list purchase orders", _po_list)
    listing.add_argument("--status", choices=purchasing.PO_STATUSES)
    listing.add_argument("--supplier")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a purchase order", _po_show)
    show.add_argument("number")
    add_line = leaf(sub, "add-line", "append a line to a draft order", _po_add_line)
    add_line.add_argument("number")
    add_line.add_argument("item")
    add_line.add_argument("qty", type=int)
    add_line.add_argument("unit_cents", type=int)
    add_line.add_argument("--description", default="")
    remove_line = leaf(sub, "remove-line", "remove a line from a draft order", _po_remove_line)
    remove_line.add_argument("number")
    remove_line.add_argument("line_no", type=int)
    approve = leaf(sub, "approve", "approve a draft order for receiving", _po_approve)
    approve.add_argument("number")
    cancel = leaf(sub, "cancel", "cancel an order nothing arrived against", _po_cancel)
    cancel.add_argument("number")
    cancel.add_argument("--reason", default="")
    receive = leaf(sub, "receive", "record a delivery against an order", _po_receive)
    receive.add_argument("number")
    receive.add_argument(
        "--line",
        action="append",
        required=True,
        metavar="LINE_NO:RECEIVED[:REJECTED]",
        help="receipt line, repeatable",
    )
    receive.add_argument("--at", help="receipt time, UTC ISO (default now)")
    receive.add_argument("--reference", help="delivery note reference")
    receive.add_argument("--note", default="")


def _register_invoices(leaves: Any) -> None:
    sub = group(leaves, "invoice", "supplier invoices and payments")
    record = leaf(sub, "record", "record a supplier invoice against an order", _invoice_record)
    record.add_argument("supplier")
    record.add_argument("invoice_number")
    record.add_argument("purchase_order")
    record.add_argument("--issued", required=True, help="issue date, YYYY-MM-DD")
    record.add_argument("--due", help="due date, YYYY-MM-DD (default: supplier terms)")
    record.add_argument(
        "--line",
        action="append",
        required=True,
        metavar="LINE_NO:QTY:UNIT_CENTS",
        help="invoice line, repeatable; LINE_NO 0 for unmatched charges",
    )
    record.add_argument("--note", default="")
    listing = leaf(sub, "list", "list supplier invoices", _invoice_list)
    listing.add_argument("--supplier")
    listing.add_argument("--purchase-order")
    listing.add_argument("--outstanding", action="store_true", help="only unpaid balances")
    listing.add_argument("--limit", type=int, default=200)
    show = leaf(sub, "show", "show a supplier invoice", _invoice_show)
    show.add_argument("supplier")
    show.add_argument("invoice_number")
    void = leaf(sub, "void", "void an unpaid supplier invoice", _invoice_void)
    void.add_argument("supplier")
    void.add_argument("invoice_number")
    void.add_argument("--reason", default="")
    pay = leaf(sub, "pay", "pay part or all of a supplier invoice", _invoice_pay)
    pay.add_argument("supplier")
    pay.add_argument("invoice_number")
    pay.add_argument("amount_cents", type=int)
    pay.add_argument("--paid-at", help="payment date, YYYY-MM-DD (default today)")
    pay.add_argument("--reference", help="payment reference")
    pay.add_argument("--note", default="")
