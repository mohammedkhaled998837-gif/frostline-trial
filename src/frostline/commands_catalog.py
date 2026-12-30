"""CLI groups: customers and their products.

Examples:
    frostline customer add ACME --name "Acme Foods" --terms-days 14 --credit-limit 5000.00
    frostline customer summary ACME
    frostline product add ACME SKU-100 --name "Frozen peas 10kg" --temp-class frozen \\
        --allowed-chamber-kinds freezer,blast
    frostline product list --customer ACME --temp-class chilled
"""

from __future__ import annotations

import argparse
from typing import Any

from frostline import catalog
from frostline.argsutil import add_pagination
from frostline.command_common import emit_result, group, leaf, list_handler, result_handler
from frostline.money import parse_cents

_CUSTOMER_COLUMNS = ["code", "name", "status", "email", "billing_terms_days", "credit_limit"]
_PRODUCT_COLUMNS = [
    "customer_code",
    "sku",
    "name",
    "unit",
    "temp_class",
    "status",
    "shelf_life_days",
]


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------


def _cmd_customer_add(args: argparse.Namespace) -> int:
    record = catalog.create_customer(
        args.conn,
        code=args.code,
        name=args.name,
        email=args.email,
        phone=args.phone,
        billing_terms_days=args.terms_days,
        credit_limit_cents=parse_cents(args.credit_limit, field="credit limit")
        if args.credit_limit is not None
        else 0,
        actor=args.actor,
    )
    return emit_result(args, record)


_cmd_customer_list = list_handler(
    catalog.list_customers,
    _CUSTOMER_COLUMNS,
    (
        ("status", "status"),
        ("search", "search"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)


_cmd_customer_show = result_handler(catalog.get_customer, positional=("code",), actor=False)


def _cmd_customer_update(args: argparse.Namespace) -> int:
    record = catalog.update_customer(
        args.conn,
        args.code,
        name=args.name,
        email=args.email,
        phone=args.phone,
        billing_terms_days=args.terms_days,
        credit_limit_cents=parse_cents(args.credit_limit, field="credit limit")
        if args.credit_limit is not None
        else None,
        actor=args.actor,
    )
    return emit_result(args, record)


_cmd_customer_status = result_handler(catalog.set_customer_status, positional=("code", "status"))
_cmd_customer_summary = result_handler(catalog.customer_summary, positional=("code",), actor=False)


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------


_PRODUCT_FIELDS = (
    ("name", "name"),
    ("unit", "unit"),
    ("temp_class", "temp_class"),
    ("allowed_chamber_kinds", "allowed_chamber_kinds"),
    ("shelf_life_days", "shelf_life_days"),
    ("weight_grams", "weight_grams"),
)
_cmd_product_add = result_handler(
    catalog.create_product,
    (("customer_code", "customer"), ("sku", "sku"), *_PRODUCT_FIELDS),
)


_cmd_product_list = list_handler(
    catalog.list_products,
    _PRODUCT_COLUMNS,
    (
        ("customer_code", "customer"),
        ("temp_class", "temp_class"),
        ("status", "status"),
        ("search", "search"),
        ("limit", "limit"),
        ("offset", "offset"),
    ),
)


_cmd_product_show = result_handler(catalog.get_product, positional=("customer", "sku"), actor=False)
_cmd_product_update = result_handler(
    catalog.update_product, _PRODUCT_FIELDS, positional=("customer", "sku")
)
_cmd_product_status = result_handler(
    catalog.set_product_status, positional=("customer", "sku", "status")
)
_cmd_product_summary = result_handler(
    catalog.product_summary, positional=("customer", "sku"), actor=False
)


def register(subparsers: Any) -> None:
    _register_customer(subparsers)
    _register_product(subparsers)


def _register_customer(subparsers: Any) -> None:
    customer_commands = group(subparsers, "customer", "customers who store goods here")

    add = leaf(customer_commands, "add", "register a customer", _cmd_customer_add)
    add.add_argument("code", help="customer code, unique across the site")
    add.add_argument("--name", required=True)
    add.add_argument("--email", default="")
    add.add_argument("--phone", default="")
    add.add_argument(
        "--terms-days",
        type=int,
        required=True,
        help="billing terms in days, from the customer agreement (no default)",
    )
    add.add_argument("--credit-limit", help="credit limit as money, e.g. 5000.00")

    listing = leaf(customer_commands, "list", "list customers", _cmd_customer_list)
    listing.add_argument("--status", choices=list(catalog.CUSTOMER_STATUSES))
    listing.add_argument("--search", help="substring of code or name")
    add_pagination(listing)

    show = leaf(customer_commands, "show", "show one customer", _cmd_customer_show)
    show.add_argument("code")

    update = leaf(
        customer_commands, "update", "update contact or billing fields", _cmd_customer_update
    )
    update.add_argument("code")
    update.add_argument("--name")
    update.add_argument("--email")
    update.add_argument("--phone")
    update.add_argument("--terms-days", type=int)
    update.add_argument("--credit-limit", help="credit limit as money, e.g. 5000.00")

    status = leaf(customer_commands, "status", "activate, suspend, or close", _cmd_customer_status)
    status.add_argument("code")
    status.add_argument("status", choices=list(catalog.CUSTOMER_STATUSES))

    summary = leaf(
        customer_commands,
        "summary",
        "products, stock, open orders, and balance",
        _cmd_customer_summary,
    )
    summary.add_argument("code")


def _register_product(subparsers: Any) -> None:
    product_commands = group(subparsers, "product", "products customers store here")

    padd = leaf(product_commands, "add", "register a product for a customer", _cmd_product_add)
    padd.add_argument("customer", help="customer code")
    padd.add_argument("sku", help="SKU, unique within the customer")
    padd.add_argument("--name", required=True)
    padd.add_argument("--unit", default="case", help="unit of measure (default: case)")
    padd.add_argument(
        "--temp-class",
        required=True,
        choices=list(catalog.TEMP_CLASSES),
        help="temperature class from the product specification (no default)",
    )
    padd.add_argument(
        "--allowed-chamber-kinds",
        required=True,
        help="chamber kinds that may hold this product, comma-separated "
        "(for example freezer,blast), from the product specification (no default)",
    )
    padd.add_argument("--shelf-life-days", type=int, default=0)
    padd.add_argument("--weight-grams", type=int, default=0)

    plisting = leaf(product_commands, "list", "list products", _cmd_product_list)
    plisting.add_argument("--customer", help="only this customer code")
    plisting.add_argument("--temp-class", choices=list(catalog.TEMP_CLASSES))
    plisting.add_argument("--status", choices=list(catalog.PRODUCT_STATUSES))
    plisting.add_argument("--search", help="substring of SKU or name")
    add_pagination(plisting)

    pshow = leaf(product_commands, "show", "show one product", _cmd_product_show)
    pshow.add_argument("customer")
    pshow.add_argument("sku")

    pupdate = leaf(product_commands, "update", "update product fields", _cmd_product_update)
    pupdate.add_argument("customer")
    pupdate.add_argument("sku")
    pupdate.add_argument("--name")
    pupdate.add_argument("--unit")
    pupdate.add_argument("--temp-class", choices=list(catalog.TEMP_CLASSES))
    pupdate.add_argument(
        "--allowed-chamber-kinds",
        help="chamber kinds that may hold this product, comma-separated",
    )
    pupdate.add_argument("--shelf-life-days", type=int)
    pupdate.add_argument("--weight-grams", type=int)

    pstatus = leaf(product_commands, "status", "discontinue or reactivate", _cmd_product_status)
    pstatus.add_argument("customer")
    pstatus.add_argument("sku")
    pstatus.add_argument("status", choices=list(catalog.PRODUCT_STATUSES))

    psummary = leaf(
        product_commands, "summary", "stock position for a product", _cmd_product_summary
    )
    psummary.add_argument("customer")
    psummary.add_argument("sku")
